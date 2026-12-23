"""System Manager-only Desk access to preview-first lot cleanup. No automatic cleanup."""
import frappe
from beveren_health.scripts.dispensing_lot_cleanup import _execute

MAX_LOTS = 100
BROWSE_SCOPES = 5


def _authorize():
    if frappe.session.user == 'Guest' or 'System Manager' not in frappe.get_roles():
        frappe.throw('Only the System Manager role can access Dispensing Lot Cleanup.', frappe.PermissionError)


def _names(value):
    value = frappe.parse_json(value) if isinstance(value, str) else value
    if not isinstance(value, list) or not value or len(value) > MAX_LOTS:
        frappe.throw('Select between 1 and 100 lots.')
    if any(not isinstance(name, str) or not name.strip() for name in value) or len(set(value)) != len(value):
        frappe.throw('Lot IDs must be unique nonempty strings.')
    return value


@frappe.whitelist()
def preview(lot_names=None, item=None, warehouse=None, batch=None):
    _authorize()
    if lot_names:
        names = _names(lot_names)
    else:
        filters = {key: value for key, value in (
            ('item', item), ('warehouse', warehouse), ('batch_no', batch)) if value}
        if not filters:
            frappe.throw('Select lots or enter at least one filter before previewing.')
        names = frappe.get_all('Dispensing Lot', filters=filters, pluck='name',
                               order_by='name asc', limit_page_length=MAX_LOTS + 1)
        if len(names) > MAX_LOTS:
            frappe.throw('More than 100 lots match. Narrow the filters or select fewer lots.')
        if not names:
            return dict(mode='preview', inspected=0, counts={}, rows=[], approvals={})
    return _prepare_preview(names)


def _prepare_preview(names, preview_context=None):
    def execute(selected):
        options = dict(preview_context=preview_context) if preview_context is not None else {}
        return _execute(names=selected, **options)

    result = execute(names)
    eligible = [row['name'] for row in result['rows'] if row['action'] == 'eligible']
    result['approvals'] = {}
    if eligible:
        # Approval applies to exactly this eligible set, not to unchanged/review
        # rows. Re-preview that set; never approve by silently excluding a needed
        # correction in the same batch.
        ready = execute(eligible)
        ready_rows = {row['name']: row for row in ready['rows']}
        for row in result['rows']:
            if row['name'] in ready_rows:
                row.update(ready_rows[row['name']])
        result['approvals'] = {row['name']: row['fingerprint'] for row in ready['rows']
                               if row['action'] == 'eligible'}
        # Do not approve a partial group if any candidate changed during preview.
        if len(result['approvals']) != len(eligible):
            result['approvals'] = {}
            for row in result['rows']:
                if row['action'] == 'eligible':
                    row.update(action='review', reason='Data changed during preview. Run preview again.')
    from collections import Counter
    unchanged = result['counts'].get('unchanged', 0)
    result['counts'] = dict(Counter(row['action'] for row in result['rows']))
    if unchanged:
        result['counts']['unchanged'] = unchanged
    return result


@frappe.whitelist(methods=['POST'])
def apply_cleanup(lot_names, expected):
    _authorize()
    names = _names(lot_names)
    expected = frappe.parse_json(expected) if isinstance(expected, str) else expected
    # Engine verifies all fingerprints and batch checks before any write.
    return _execute(apply=True, names=names, expected=expected)


@frappe.whitelist()
def candidates(start=0, item=None, warehouse=None, batch=None):
    """Read-only incremental browse; keep whole batch scopes on each page.

    Scope totals include unchanged batches. The UI skips empty result windows,
    avoiding an expensive full-site scan just to render the first page.
    """
    _authorize()
    try:
        start = int(start)
    except (TypeError, ValueError):
        frappe.throw('Invalid page offset.')
    if start < 0:
        frappe.throw('Invalid page offset.')
    conditions, values = [], []
    for field, value in (('item', item), ('warehouse', warehouse), ('batch_no', batch)):
        if value:
            conditions.append(f'`{field}` = %s')
            values.append(value)
    where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
    grouped = f'SELECT item, warehouse, batch_no FROM `tabDispensing Lot`{where} GROUP BY item, warehouse, batch_no'
    total = frappe.db.sql(f'SELECT COUNT(*) FROM ({grouped}) scopes', tuple(values))[0][0]
    scopes = frappe.db.sql(grouped + ' ORDER BY item, warehouse, batch_no LIMIT %s OFFSET %s',
                           tuple(values + [BROWSE_SCOPES, start]), as_dict=True)
    rows, approvals, inspected, unchanged = [], {}, 0, 0
    for scope in scopes:
        names = frappe.get_all('Dispensing Lot', filters={
            'item': scope.item, 'warehouse': scope.warehouse, 'batch_no': scope.batch_no,
        }, pluck='name', order_by='name asc', limit_page_length=0)
        if not names:
            continue
        # Large scopes may still be inspected, but never silently truncate them
        # or allow an oversized write request through the bounded page API.
        result = preview(lot_names=names) if len(names) <= MAX_LOTS else _execute(names=names)
        inspected += result['inspected']
        unchanged += result['counts'].get('unchanged', 0)
        batch_approvals = result.get('approvals', {})
        over_limit = len(names) > MAX_LOTS or len(approvals) + len(batch_approvals) > MAX_LOTS
        if over_limit:
            for row in result['rows']:
                if row['action'] == 'eligible':
                    row.update(action='review', reason='Correction group exceeds the page apply limit. Narrow filters or review through maintenance tooling.')
        else:
            approvals.update(batch_approvals)
        rows.extend(result['rows'])
    from collections import Counter
    counts = dict(Counter(row['action'] for row in rows))
    counts['unchanged'] = unchanged
    next_start = start + len(scopes)
    return dict(mode='preview', inspected=inspected, rows=rows, approvals=approvals,
                counts=counts, start=start, next_start=next_start,
                total_scopes=total, has_more=next_start < total)


@frappe.whitelist(methods=['POST'])
def start_bulk_preview(item=None, warehouse=None, batch=None):
    from . import bulk_cleanup
    return bulk_cleanup.start_preview(item=item,warehouse=warehouse,batch=batch)


@frappe.whitelist()
def bulk_status(job_id):
    from . import bulk_cleanup
    return bulk_cleanup.status(job_id)


@frappe.whitelist(methods=['POST'])
def start_bulk_apply(job_id, approved=False):
    from . import bulk_cleanup
    return bulk_cleanup.start_apply(job_id,approved=approved)
