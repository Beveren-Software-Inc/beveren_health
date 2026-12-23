"""Bulk preview/approval/job tests; all queues and persistence are mocked."""
import copy
import fnmatch
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch
from beveren_health.beveren_health.page.dispensing_lot_cleanup import bulk_cleanup as bulk
import frappe


class Cache:
    def __init__(self):self.values={}
    def set_value(self,key,value,**kwargs):self.values[key]=copy.deepcopy(value)
    def get_value(self,key,**kwargs):return copy.deepcopy(self.values.get(key))
    def lock(self,*args,**kwargs):return nullcontext()
    def make_key(self,key):return ('test|'+key).encode()
    def scan_iter(self,match):
        return iter([self.make_key(key) for key in self.values if fnmatch.fnmatch(self.make_key(key).decode(),match.decode())])
    def ttl(self,key):return 3600


class BulkTest(unittest.TestCase):
    def setUp(self):
        self.cache=Cache();self.db=Mock();self.queue=Mock();self.page=Mock(MAX_LOTS=100)
        self.engine=Mock()
        self.context=Mock(return_value=dict(scope_names={('I','W','B'):['A','B','R']}))
        patches=[patch.object(bulk,'_page',return_value=self.page),
                 patch.object(bulk,'_execute',self.engine),
                 patch.object(bulk,'_build_preview_context',self.context),
                 patch.object(bulk.frappe,'cache',return_value=self.cache),
                 patch.object(bulk.frappe,'db',self.db),
                 patch.object(bulk.frappe,'session',SimpleNamespace(user='CEO')),
                 patch.object(bulk.frappe,'local',SimpleNamespace(site='serene.localhost')),
                 patch.object(bulk.frappe,'enqueue',self.queue),
                 patch.object(bulk.frappe,'throw',side_effect=PermissionError('blocked'))]
        for p in patches:p.start();self.addCleanup(p.stop)

    def state(self,phase='ready'):
        state=dict(job_id='a'*32,owner='CEO',filters={},phase=phase,eligible=2,review=1,
                   unchanged=0,updated=0,skipped=0,checked_groups=0,total_groups=1,sample=[],errors=[])
        if phase=='queued':state.update(eligible=0,review=0)
        bulk._store(state)
        return state

    def manifest(self,groups=None):
        self.cache.set_value(bulk._key('manifest','a'*32),groups or [dict(names=['A','B'],expected={'A':'one','B':'two'})])

    def test_select_all_queues_preview_only_with_filters(self):
        state=bulk.start_preview(item='I',warehouse='W',batch='B')
        self.assertEqual(state['phase'],'queued')
        self.assertEqual(state['filters'],{'item':'I','warehouse':'W','batch_no':'B'})
        self.assertEqual(self.queue.call_args.args[0],bulk._scan_all)
        self.engine.assert_not_called();self.db.commit.assert_not_called()

    def test_authorization_and_owner_checks(self):
        self.page._authorize.side_effect=PermissionError('System Manager only')
        with self.assertRaises(PermissionError):bulk.start_preview()
        self.queue.assert_not_called()
        self.page._authorize.side_effect=None
        self.state()
        with patch.object(bulk.frappe,'session',SimpleNamespace(user='OTHER')):
            with self.assertRaises(PermissionError):bulk.status('a'*32)

    def test_full_scan_is_readonly_and_excludes_review(self):
        self.state('queued')
        self.page._prepare_preview.return_value=dict(inspected=3,approvals={'A':'one','B':'two'},counts={'eligible':2,'review':1},rows=[dict(name='A',action='eligible'),dict(name='B',action='eligible'),dict(name='R',action='review')])
        with patch.object(bulk.frappe,'get_all',side_effect=[[frappe._dict(item='I',warehouse='W',batch_no='B')],['A','B','R']]):
            bulk._scan_all('a'*32,'CEO')
        state=bulk.status('a'*32)
        self.assertEqual(state['phase'],'ready');self.assertEqual(state['eligible'],2)
        self.assertEqual(state['review'],1)
        groups=self.cache.get_value(bulk._key('manifest','a'*32))
        self.assertEqual(groups,[dict(names=['A','B'],expected={'A':'one','B':'two'})])
        self.db.sql.assert_called_once_with('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
        self.db.commit.assert_not_called();self.db.set_value.assert_not_called()
        self.engine.assert_not_called()

    def test_apply_requires_separate_confirmation_and_cannot_replay(self):
        self.state();self.manifest()
        with self.assertRaises(PermissionError):bulk.start_apply('a'*32,approved=False)
        self.queue.assert_not_called()
        state=bulk.start_apply('a'*32,approved=True)
        self.assertEqual(state['phase'],'apply_queued')
        self.assertEqual(self.queue.call_args.args[0],bulk._apply_all)
        with self.assertRaises(PermissionError):bulk.start_apply('a'*32,approved=True)
        self.assertEqual(self.queue.call_count,1);self.engine.assert_not_called()

    def test_expired_manifest_cannot_apply(self):
        self.state()
        with self.assertRaises(PermissionError):bulk.start_apply('a'*32,approved=True)
        self.engine.assert_not_called()

    def test_apply_revalidates_batches_and_skips_stale(self):
        self.state('apply_queued')
        self.manifest([dict(names=['A'],expected={'A':'stale'}),dict(names=['B'],expected={'B':'fresh'})])
        self.engine.side_effect=[ValueError('preview is stale'),dict(counts={'updated':1})]
        bulk._apply_all('a'*32,'CEO')
        state=bulk.status('a'*32)
        self.assertEqual(state['phase'],'completed')
        self.assertEqual(state['updated'],1);self.assertEqual(state['skipped'],1)
        self.assertEqual(self.db.commit.call_count,1)
        self.db.set_value.assert_not_called()
        self.assertEqual(self.engine.call_args_list[0].kwargs,dict(apply=True,names=['A'],expected={'A':'stale'}))

    def test_large_groups_remain_review_only(self):
        self.state('queued')
        self.engine.return_value=dict(counts={'eligible':101,'review':0},rows=[])
        self.context.return_value=dict(scope_names={('I','W','B'):[f'L{i}' for i in range(101)]})
        with patch.object(bulk.frappe,'get_all',side_effect=[[frappe._dict(item='I',warehouse='W',batch_no='B')],[f'L{i}' for i in range(101)]]):
            bulk._scan_all('a'*32,'CEO')
        state=bulk.status('a'*32)
        self.assertEqual(state['eligible'],0);self.assertEqual(state['review'],101)
        self.page._prepare_preview.assert_not_called();self.db.commit.assert_not_called()

    def test_scan_failure_never_applies(self):
        self.state('queued')
        self.context.side_effect=RuntimeError('scan failed')
        with patch.object(bulk.frappe,'get_all',side_effect=RuntimeError('scan failed')):
            with self.assertRaises(RuntimeError):bulk._scan_all('a'*32,'CEO')
        self.assertEqual(bulk.status('a'*32)['phase'],'failed')
        self.engine.assert_not_called();self.db.commit.assert_not_called()

    def test_duplicate_worker_does_not_repeat_apply(self):
        self.state('completed');self.manifest()
        bulk._apply_all('a'*32,'CEO')
        self.engine.assert_not_called()

    def test_repeated_selection_reuses_running_scan(self):
        self.state('scanning')
        state=bulk.start_preview()
        self.assertEqual(state['job_id'],'a'*32)
        self.queue.assert_not_called()

    def test_repeated_selection_reuses_queued_scan(self):
        self.state('queued')
        state=bulk.start_preview()
        self.assertEqual(state['job_id'],'a'*32)
        self.queue.assert_not_called()

    def test_old_queued_status_redirects_to_active_scan(self):
        active=self.state('scanning')
        queued=dict(active,job_id='b'*32,phase='queued')
        bulk._store(queued)
        self.assertEqual(bulk.status('b'*32)['job_id'],'a'*32)
        self.assertEqual(bulk._load('b'*32)['phase'],'redirected')

    def test_duplicate_queued_worker_does_not_rescan(self):
        active=self.state('ready');self.manifest()
        queued=dict(active,job_id='b'*32,phase='queued')
        bulk._store(queued)
        bulk._scan_all('b'*32,'CEO')
        self.context.assert_not_called()
        self.assertEqual(bulk.status('b'*32)['job_id'],'a'*32)

    def test_different_filters_do_not_reuse_another_scan(self):
        self.state('scanning')
        result=bulk.start_preview(item='OTHER')
        self.assertNotEqual(result['job_id'],'a'*32)
        self.queue.assert_called_once()


if __name__=='__main__':unittest.main()
