"""Explicit System Manager bulk selection. Preview manifests live in Redis, not accounting.

No app hook runs these jobs. A preview only reads the database; apply requires
separate approval and revalidates each complete batch group before writing lots.
"""
import re
import uuid
import time
import frappe
from beveren_health.scripts.dispensing_lot_cleanup import _execute
from .preview_snapshot import build as _build_preview_context

TTL = 3600


def _page():
    from beveren_health.beveren_health.page.dispensing_lot_cleanup import dispensing_lot_cleanup
    return dispensing_lot_cleanup


def _key(kind, job_id):
    if not isinstance(job_id, str) or not re.fullmatch(r'[a-f0-9]{32}', job_id):
        frappe.throw('Invalid cleanup selection.')
    return f'lot-cleanup-bulk:{frappe.local.site}:{kind}:{job_id}'


def _store(state):
    state['heartbeat'] = time.time()
    frappe.cache().set_value(_key('state', state['job_id']), state, expires_in_sec=TTL)


def _load(job_id, owner=None):
    state = frappe.cache().get_value(_key('state', job_id), use_local_cache=False)
    if not state or state['owner'] != (owner or frappe.session.user):
        frappe.throw('Cleanup selection expired or belongs to another user. Scan again.')
    return state


def _existing(filters, owner, exclude=None):
    """Reuse an active scan or a recently completed identical selection."""
    cache = frappe.cache()
    prefix = cache.make_key('')
    matches = []
    pattern = cache.make_key(f'lot-cleanup-bulk:{frappe.local.site}:state:*')
    for raw_key in cache.scan_iter(match=pattern):
        key = raw_key[len(prefix):].decode()
        state = cache.get_value(key,use_local_cache=False)
        if not state or state['job_id']==exclude or state['owner']!=owner or state['filters']!=filters:
            continue
        phase = state['phase']
        if phase not in ('queued','preparing','scanning','ready'):
            continue
        age = time.time()-state['heartbeat'] if state.get('heartbeat') else TTL-cache.ttl(raw_key)
        if age > (120 if phase=='ready' else 1800):
            continue
        if phase=='ready' and cache.get_value(_key('manifest',state['job_id']),use_local_cache=False) is None:
            continue
        rank = 3 if phase=='ready' else 2 if phase in ('preparing','scanning') else 1
        matches.append((rank,state.get('checked_groups',0),state['job_id'],state))
    return max(matches,key=lambda row:row[:3])[3] if matches else None


def status(job_id):
    _page()._authorize()
    state = _load(job_id)
    for _ in range(5):
        if state['phase']=='redirected':
            state=_load(state['target_job'])
        else:
            break
    if state['phase']=='queued':
        active = _existing(state['filters'],state['owner'],exclude=state['job_id'])
        if active and active['phase']!='queued':
            state.update(phase='redirected',target_job=active['job_id'])
            _store(state)
            return active
    return state


def start_preview(item=None, warehouse=None, batch=None):
    _page()._authorize()
    filters = {key: value for key, value in (
        ('item', item), ('warehouse', warehouse), ('batch_no', batch)) if value}
    if any(not isinstance(value, str) or len(value) > 140 for value in filters.values()):
        frappe.throw('Invalid cleanup filter.')
    with frappe.cache().lock(f'lot-cleanup-scan-request:{frappe.local.site}:{frappe.session.user}',timeout=30,blocking_timeout=1):
        existing = _existing(filters,frappe.session.user)
        if existing:
            return existing
        return _queue_preview(filters)


def _queue_preview(filters):
    state = dict(job_id=uuid.uuid4().hex, owner=frappe.session.user, filters=filters,
                 phase='queued', checked_groups=0, total_groups=0, eligible=0,
                 review=0, unchanged=0, updated=0, skipped=0, sample=[], errors=[])
    _store(state)
    try:
        frappe.enqueue(_scan_all, queue='long', timeout=1800,
                       job_id='lot-cleanup-scan-' + state['job_id'],
                       selection=state['job_id'], owner=state['owner'])
    except Exception:
        state.update(phase='failed', error='Could not queue the scan. Check background workers.')
        _store(state)
        raise
    return state


def _scan_all(selection, owner):
    _page()._authorize()
    state = _load(selection, owner)
    if state['phase'] != 'queued':
        return
    active = _existing(state['filters'],owner,exclude=selection)
    if active and active['phase']!='queued':
        state.update(phase='redirected',target_job=active['job_id'])
        _store(state)
        return
    groups = []
    frappe.db.rollback()
    frappe.db.sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
    try:
        state['phase']='preparing'
        _store(state)
        context = _build_preview_context(state['filters'])
        state.update(phase='scanning',total_groups=len(context['scope_names']))
        _store(state)
        for scope,names in context['scope_names'].items():
            if names:
                result = (_page()._prepare_preview(names,preview_context=context) if len(names) <= _page().MAX_LOTS
                          else _execute(names=names,preview_context=context))
                approvals = result.get('approvals', {})
                if approvals:
                    groups.append(dict(names=sorted(approvals), expected=approvals))
                    state['eligible'] += len(approvals)
                    state['sample'].extend([row for row in result['rows']
                        if row['name'] in approvals][:max(0,20-len(state['sample']))])
                state['review'] += result['counts'].get('review',0)
                if len(names) > _page().MAX_LOTS:
                    state['review'] += result['counts'].get('eligible',0)
                state['unchanged'] += result['counts'].get('unchanged',0)
            state['checked_groups'] += 1
            if state['checked_groups'] % 10 == 0:
                _store(state)
        frappe.cache().set_value(_key('manifest', selection), groups, expires_in_sec=TTL)
        state['phase'] = 'ready'
        _store(state)
    except Exception as exc:
        state.update(phase='failed', error=str(exc))
        _store(state)
        raise
    finally:
        frappe.db.rollback()


def start_apply(job_id, approved=False):
    _page()._authorize()
    approved = frappe.parse_json(approved) if isinstance(approved,str) else approved
    if approved is not True:
        frappe.throw('Confirm approval of the complete eligible selection first.')
    with frappe.cache().lock(_key('lock', job_id), timeout=30, blocking_timeout=1):
        state = _load(job_id)
        groups = frappe.cache().get_value(_key('manifest',job_id))
        if state['phase'] != 'ready' or not state['eligible'] or not groups:
            frappe.throw('No ready eligible selection. Run a new scan.')
        state.update(phase='apply_queued', checked_groups=0, total_groups=len(groups))
        _store(state)
        try:
            frappe.enqueue(_apply_all, queue='long', timeout=1800,
                           job_id='lot-cleanup-apply-' + job_id,
                           selection=job_id, owner=state['owner'])
        except Exception:
            state['phase']='ready'
            _store(state)
            raise
        return state


def _apply_all(selection, owner):
    _page()._authorize()
    state = _load(selection, owner)
    if state['phase'] != 'apply_queued':
        return
    try:
        # Serialize bulk cleanup jobs on this site. Live stock isn't rewritten;
        # changed stock/lot snapshots are rejected by the existing engine.
        with frappe.cache().lock(f'lot-cleanup-bulk-apply:{frappe.local.site}',timeout=1800,blocking_timeout=1):
            groups = frappe.cache().get_value(_key('manifest',selection))
            if not groups:
                raise ValueError('Selection expired. Scan again.')
            state['phase']='applying'
            _store(state)
            for group in groups:
                try:
                    result = _execute(apply=True,names=group['names'],expected=group['expected'])
                    frappe.db.commit()
                    state['updated'] += result['counts'].get('updated',0)
                except Exception as exc:
                    frappe.db.rollback()
                    state['skipped'] += len(group['names'])
                    if len(state['errors']) < 50:
                        state['errors'].append(dict(lots=group['names'],reason=str(exc)))
                state['checked_groups'] += 1
                _store(state)
            state['phase']='completed'
            _store(state)
    except Exception as exc:
        frappe.db.rollback()
        state.update(phase='failed',error=str(exc))
        _store(state)
        raise
