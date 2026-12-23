"""Preview/rebuild stored lot balances from existing transactions; local sites only.

Bench: bench --site serene.localhost execute
beveren_health.scripts.dispensing_lot_cleanup.run

Default is read-only. Applying requires apply=true, explicit names and the
{name: fingerprint} mapping from an approved preview. No stock/accounting writes,
new lot transactions, automatic stock matching, commits or permission bypasses.
The caller owns the transaction; Bench commits successful execute calls.
"""
import copy
import hashlib
import json
import math
from collections import Counter

import frappe

OPEN = frozenset({'Active', 'Partially Sold'})
FIELDS = ('remaining_qty', 'status', 'serial_no')
TOLERANCE = 0.000001
BATCH_TOLERANCE = 0.00001  # Stock UOM; tolerate conversion rounding only.


def _state(doc):
    return {key: doc.get(key) for key in FIELDS}


def _fingerprint(doc):
    # Includes modified, scope and the complete transaction history.
    payload = json.dumps(doc.as_dict(), sort_keys=True, default=str)
    return hashlib.sha256(payload.encode()).hexdigest()


def _plan(doc, batch_items=None):
    before = _state(doc)
    row = dict(name=doc.name, item=doc.item, warehouse=doc.warehouse,
               batch=doc.batch_no, before=before, fingerprint=_fingerprint(doc))
    candidate = copy.deepcopy(doc)
    try:
        if not all((doc.item, doc.warehouse, doc.batch_no, doc.stock_uom, doc.uom)):
            raise ValueError('Missing item, warehouse, batch or UOM; review manually')
        if not math.isfinite(float(before['remaining_qty'])):
            raise ValueError('Invalid stored quantity; review manually')
        if batch_items is None:
            candidate.validate_batch_item()
        elif batch_items.get(doc.batch_no) != doc.item:
            raise ValueError('Missing batch or batch/item mismatch')
        candidate.set_remaining_qty()
        candidate.set_status()
        after = _state(candidate)
        row['after'] = after
        quantity = float(after['remaining_qty'])
        if not math.isfinite(quantity) or quantity < 0:
            raise ValueError('Recalculated quantity is invalid')
        if after == before:
            row.update(action='unchanged', reason='Stored values already match')
        elif doc.status not in OPEN:
            row.update(action='review', reason='Closed lot: never automatically reopen or alter')
        elif quantity > float(before['remaining_qty']) + TOLERANCE:
            row.update(action='review', reason='Quantity increase requires manual review')
        elif after['serial_no'] not in (before['serial_no'], None, ''):
            row.update(action='review', reason='Restoring/changing a serial requires manual review')
        else:
            row.update(action='eligible', reason='Rebuild derived balance/status from existing history')
    except Exception as exc:
        row.update(action='review', reason=str(exc))
    return row


def _guard():
    site = getattr(frappe.local, 'site', '') or ''
    if not site.endswith('.localhost'):
        raise PermissionError('Cleanup is restricted to local .localhost sites')
    if frappe.session.user != 'Administrator':
        raise PermissionError('Run explicitly as Administrator')


def _batch_stock(item, warehouse, batch):
    from erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle import get_batch_qty_for_stock

    # Physical stock, including expired batches; do not subtract reservations.
    return float(get_batch_qty_for_stock(
        item_code=item, warehouse=warehouse, batch_no=batch,
        for_stock_levels=True, ignore_reserved_stock=True,
        consider_negative_batches=True, do_not_check_future_batches=True,
    ))


def _scope_snapshot(item, warehouse, batch):
    stock_uom = frappe.db.get_value('Item', item, 'stock_uom')
    if not stock_uom or frappe.db.get_value('Batch', batch, 'item') != item:
        raise ValueError('Missing stock UOM or batch/item mismatch')
    factors = {r.uom: float(r.conversion_factor or 0) for r in frappe.get_all(
        'UOM Conversion Detail', filters={'parent': item, 'parenttype': 'Item'},
        fields=['uom', 'conversion_factor'], limit_page_length=0)}
    factors[stock_uom] = 1.0
    peers = frappe.get_all('Dispensing Lot', filters={
        'item': item, 'warehouse': warehouse, 'batch_no': batch,
        'status': ['in', sorted(OPEN)],
    }, fields=['name', 'remaining_qty', 'status', 'uom', 'modified'],
        order_by='name asc', limit_page_length=0)
    return dict(stock_uom=stock_uom, batch_stock=_batch_stock(item, warehouse, batch),
                factors=factors, peers=[dict(peer) for peer in peers])


def _check_batches(rows, docs, snapshots=None):
    scopes = {}
    for row in rows:
        scopes.setdefault((row['item'], row['warehouse'], row['batch']), []).append(row)
    for scope, group in scopes.items():
        snapshot = None
        try:
            snapshot = snapshots[scope] if snapshots is not None else _scope_snapshot(*scope)
            snapshot = dict(snapshot)
            if 'peers' in snapshot:
                snapshot['peers'] = sorted(snapshot['peers'],key=lambda peer:peer['name'])
            if snapshot.get('error'):
                raise ValueError(snapshot['error'])
            stock = float(snapshot['batch_stock'])
            if not math.isfinite(stock) or stock < -BATCH_TOLERANCE:
                raise ValueError('Invalid/negative batch stock')

            def stock_qty(qty, uom):
                factor = snapshot['factors'].get(uom)
                if not factor or not math.isfinite(factor) or factor <= 0:
                    raise ValueError(f'Missing/invalid conversion for UOM {uom}')
                value = float(qty)
                if not math.isfinite(value) or value < 0:
                    raise ValueError('Invalid/negative open-lot quantity')
                return value * factor

            current = sum(stock_qty(peer['remaining_qty'], peer['uom']) for peer in snapshot['peers'])
            projected = current
            peers = {peer['name']: peer for peer in snapshot['peers']}
            for row in group:
                if row['action'] != 'eligible':
                    continue
                peer = peers.get(row['name'])
                doc = docs[row['name']]
                if not peer or any(peer[k] != doc.get(k) for k in ('remaining_qty', 'status', 'uom', 'modified')):
                    raise ValueError('Lot scope changed during preview; retry')
                projected -= stock_qty(peer['remaining_qty'], peer['uom'])
                if row['after']['status'] in OPEN:
                    projected += stock_qty(row['after']['remaining_qty'], doc.uom)
            difference = projected - stock
            check = dict(stock_uom=snapshot['stock_uom'], batch_stock=stock,
                         current_open_lot_stock_qty=current,
                         projected_open_lot_stock_qty=projected, difference=difference,
                         matches=abs(difference) <= BATCH_TOLERANCE)
            for row in group:
                row['batch_check'] = check
                if not check['matches'] and row['action'] in ('eligible', 'unchanged'):
                    row.update(action='review', reason='Projected lot total differs from batch stock; review movements manually')
        except Exception as exc:
            for row in group:
                row['batch_check'] = dict(matches=False, error=str(exc))
                if row['action'] in ('eligible', 'unchanged'):
                    row.update(action='review', reason=f'Batch stock cannot be verified: {exc}')
        # Approval includes physical stock, every open peer, UOM factors and the
        # exact proposed group. Changes in stock/another lot invalidate approval.
        context = dict(snapshot=snapshot, proposals=[
            dict(name=r['name'], before=r['before'], after=r.get('after'), action=r['action'])
            for r in group])
        encoded_context = json.dumps(context, sort_keys=True, default=str)
        for row in group:
            # Identical JSON/fingerprint, but serialize the shared batch once.
            payload = '[' + json.dumps(row['fingerprint']) + ', ' + encoded_context + ']'
            row['fingerprint'] = hashlib.sha256(payload.encode()).hexdigest()


def run(apply=False, names=None, expected=None):
    """Return preview, or atomically update only explicitly approved eligible lots.

    expected is a name -> fingerprint dict from the preview. A changed history,
    scope, batch stock, peer lots or modified timestamp invalidates approval.
    All proposed lots in a batch are checked together. No implicit all-lot apply.
    """
    _guard()
    return _execute(apply=apply, names=names, expected=expected)


def _execute(apply=False, names=None, expected=None, preview_context=None):
    """Internal engine. Callers must authorize access; never whitelist this."""
    if not isinstance(apply, bool):
        raise ValueError('apply must be a JSON boolean')
    if apply and preview_context is not None:
        raise ValueError('Applying corrections must use fresh database reads')
    names = frappe.parse_json(names) if isinstance(names, str) else names
    expected = frappe.parse_json(expected) if isinstance(expected, str) else expected
    if names is not None and (not isinstance(names, list) or not names or
                              any(not isinstance(name, str) or not name for name in names)):
        raise ValueError('names must be a nonempty list of lot IDs')
    if names and len(names) != len(set(names)):
        raise ValueError('Duplicate lot IDs are not allowed')
    if apply and (not names or not isinstance(expected, dict) or set(expected) != set(names)):
        raise ValueError('Apply requires explicit names and matching preview fingerprints')
    if names is None:
        names = frappe.get_all('Dispensing Lot', pluck='name', order_by='name asc', limit_page_length=0)
    rows = []
    savepoint = 'dispensing_lot_cleanup'
    if apply:
        frappe.db.savepoint(savepoint)
    try:
        docs = {}
        # Lock in stable order to avoid deadlocks with another cleanup.
        for name in sorted(names):
            if preview_context is not None:
                doc = frappe.get_doc(copy.deepcopy(preview_context['documents'][name]))
            else:
                doc = (frappe.get_doc('Dispensing Lot', name, for_update=True) if apply
                       else frappe.get_doc('Dispensing Lot', name))
            row = _plan(doc, batch_items=preview_context['batch_items'] if preview_context is not None else None)
            docs[name] = doc
            rows.append(row)
        _check_batches(rows, docs, snapshots=preview_context['snapshots'] if preview_context is not None else None)
        if apply:
            # Validate every approval before the first write.
            for row in rows:
                name = row['name']
                if expected[name] != row['fingerprint']:
                    raise ValueError(f'{name}: preview is stale; regenerate and review')
                if row['action'] != 'eligible':
                    raise ValueError(f'{name}: not eligible ({row["reason"]})')
            for row in rows:
                # Deliberately avoid save()/hooks: only these derived lot fields
                # may change. Keep initial qty, transactions and all ledgers intact.
                frappe.db.set_value('Dispensing Lot', row['name'], dict(row['after']))
                row['action'] = 'updated'
    except Exception:
        if apply:
            frappe.db.rollback(save_point=savepoint)
        raise
    return dict(site=frappe.local.site, mode='apply' if apply else 'preview',
                inspected=len(rows), counts=dict(Counter(r['action'] for r in rows)),
                rows=[r for r in rows if r['action'] != 'unchanged'])
