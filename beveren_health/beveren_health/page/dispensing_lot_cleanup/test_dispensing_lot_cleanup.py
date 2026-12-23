"""Endpoint permission and approval tests; no persistent records."""
import copy
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
import frappe
from beveren_health.beveren_health.page.dispensing_lot_cleanup import dispensing_lot_cleanup as page


class PageTest(unittest.TestCase):
    def setUp(self):
        self.engine=Mock()
        self.patches=[patch.object(page.frappe,'session',SimpleNamespace(user='ceo@example.com')),
                      patch.object(page.frappe,'get_roles',return_value=['System Manager']),
                      patch.object(page.frappe,'throw',side_effect=PermissionError('blocked')),
                      patch.object(page,'_execute',self.engine)]
        for p in self.patches:p.start();self.addCleanup(p.stop)

    def test_non_system_manager_and_guest_cannot_preview_or_apply(self):
        for roles,user in [(['Sales User'],'cashier'),(['CEO'],'executive'),(['System Manager'],'Guest')]:
            with patch.object(page.frappe,'get_roles',return_value=roles),patch.object(page.frappe,'session',SimpleNamespace(user=user)):
                for call in (lambda:page.preview(lot_names=['LOT']),lambda:page.apply_cleanup(['LOT'],{'LOT':'token'})):
                    with self.assertRaises(PermissionError):call()
        self.engine.assert_not_called()

    def test_preview_never_applies_and_approves_exact_eligible_set(self):
        preview=dict(mode='preview',inspected=2,counts={'eligible':1,'review':1},rows=[
            dict(name='LOT',action='eligible',fingerprint='old'),dict(name='OTHER',action='review',fingerprint='blocked')])
        ready=dict(rows=[dict(name='LOT',action='eligible',fingerprint='ready')])
        self.engine.side_effect=[preview,ready]
        result=page.preview(lot_names=['LOT','OTHER'])
        self.assertEqual(result['approvals'],{'LOT':'ready'})
        self.assertTrue(all('apply' not in call.kwargs for call in self.engine.call_args_list))

    def test_apply_passes_only_explicit_approved_set(self):
        page.apply_cleanup(['LOT'],{'LOT':'token'})
        self.engine.assert_called_once_with(apply=True,names=['LOT'],expected={'LOT':'token'})

    def test_no_unfiltered_full_scan_or_oversized_request(self):
        for kwargs in ({},{'lot_names':['LOT']*101},{'lot_names':['LOT','LOT']}):
            with self.assertRaises(PermissionError):page.preview(**kwargs)
        self.engine.assert_not_called()

    def test_filtered_query_is_bounded_and_keeps_scope(self):
        self.engine.return_value=dict(mode='preview',inspected=1,counts={'unchanged':1},rows=[])
        with patch.object(page.frappe,'get_all',return_value=['LOT']) as query:
            page.preview(item='I',warehouse='W',batch='B')
            self.assertEqual(query.call_args.kwargs['filters'],{'item':'I','warehouse':'W','batch_no':'B'})
            self.assertEqual(query.call_args.kwargs['limit_page_length'],101)

    def test_changed_candidates_are_not_approved(self):
        self.engine.side_effect=[dict(inspected=1,counts={'eligible':1},rows=[dict(name='LOT',action='eligible',fingerprint='old')]),
                                 dict(rows=[dict(name='LOT',action='review',fingerprint='new')])]
        result=page.preview(lot_names=['LOT'])
        self.assertEqual(result['approvals'],{})
        self.assertEqual(result['counts'],{'review':1})

    def test_automatic_browse_is_system_manager_only(self):
        with patch.object(page.frappe,'get_roles',return_value=['Sales User']):
            with self.assertRaises(PermissionError):page.candidates()
        self.engine.assert_not_called()

    def test_automatic_browse_uses_optional_filters_and_scope_pagination(self):
        db=Mock()
        db.sql.side_effect=[[(12,)], [frappe._dict(item='I',warehouse='W',batch_no='B')]]
        result=dict(inspected=2,rows=[dict(name='L',action='review')],counts={'review':1,'unchanged':1},approvals={})
        with patch.object(page.frappe,'db',db),patch.object(page.frappe,'get_all',return_value=['L','M']) as names,patch.object(page,'preview',return_value=result):
            data=page.candidates(start=5,item='I',warehouse='W',batch='B')
        self.assertEqual(data['next_start'],6)
        self.assertTrue(data['has_more'])
        self.assertEqual(data['total_scopes'],12)
        self.assertEqual(names.call_args.kwargs['filters'],{'item':'I','warehouse':'W','batch_no':'B'})
        self.assertEqual(names.call_args.kwargs['limit_page_length'],0)
        self.assertEqual(db.sql.call_args_list[1].args[1],('I','W','B',5,5))
        self.assertTrue(all(call.args[0].startswith('SELECT') for call in db.sql.call_args_list))
        db.set_value.assert_not_called()

    def test_unfiltered_browse_is_allowed_and_unchanged_rows_are_hidden(self):
        db=Mock();db.sql.side_effect=[[(1,)], [frappe._dict(item='I',warehouse='W',batch_no='B')]]
        with patch.object(page.frappe,'db',db),patch.object(page.frappe,'get_all',return_value=['L']),patch.object(page,'preview',return_value=dict(inspected=1,rows=[],counts={'unchanged':1},approvals={})):
            data=page.candidates()
        self.assertEqual(data['rows'],[])
        self.assertFalse(data['has_more'])
        self.assertEqual(data['next_start'],1)
        self.assertEqual(data['approvals'],{})
        self.assertNotIn(' WHERE ',db.sql.call_args_list[0].args[0])

    def test_empty_window_advances_for_incremental_scan(self):
        db=Mock();db.sql.side_effect=[[(8,)], [frappe._dict(item='I',warehouse='W',batch_no='B')]]
        with patch.object(page.frappe,'db',db),patch.object(page.frappe,'get_all',return_value=['L']),patch.object(page,'preview',return_value=dict(inspected=1,rows=[],counts={'unchanged':1},approvals={})):
            data=page.candidates(start=3)
        self.assertTrue(data['has_more'])
        self.assertEqual(data['next_start'],4)

    def test_large_scope_is_not_truncated_or_approved(self):
        db=Mock();db.sql.side_effect=[[(1,)], [frappe._dict(item='I',warehouse='W',batch_no='B')]]
        all_names=[f'L{n}' for n in range(101)]
        self.engine.return_value=dict(inspected=101,counts={'eligible':1,'unchanged':100},rows=[dict(name='L0',action='eligible')])
        with patch.object(page.frappe,'db',db),patch.object(page.frappe,'get_all',return_value=all_names):
            data=page.candidates()
        self.engine.assert_called_once_with(names=all_names)
        self.assertEqual(data['rows'][0]['action'],'review')
        self.assertEqual(data['approvals'],{})

    def test_invalid_page_offset_is_rejected(self):
        for value in (-1,'not-a-number'):
            with self.assertRaises(PermissionError):page.candidates(start=value)
        self.engine.assert_not_called()


if __name__=='__main__':unittest.main()
