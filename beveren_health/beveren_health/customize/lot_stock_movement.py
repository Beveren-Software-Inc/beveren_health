"""Shared lot allocation for stock movements without scanned lots.

Called from the existing voucher hooks, after ERPNext has posted its SLEs.
No additional SLE hook: a DN and its billing invoice must not issue stock twice.
"""

import json
import math

import frappe
from frappe import _
from frappe.utils import flt

from beveren_health.beveren_health.customize import dispensing_lot as lots

PREFIX = "Lot stock movement: "


def _metadata(transaction):
	remarks = transaction.remarks or ""
	return json.loads(remarks[len(PREFIX):]) if remarks.startswith(PREFIX) else None


def _record(lot, doc, row, direction, qty, **metadata):
	metadata.update(row=row.name, direction=direction)
	lots._append_lot_transaction(
		lot, direction, qty, lot.uom, doc.doctype, doc.name,
		doc.get("posting_date"), PREFIX + json.dumps(metadata, sort_keys=True),
	)


def _recorded(doc, row):
	return any(
		(_metadata(transaction) or {}).get("row") == row.name
		for transaction in _transactions(doc)
	)


def _transactions(doc):
	return frappe.get_all(
		"Dispensing Lot Transaction",
		filters={"reference_doctype": doc.doctype, "reference_name": doc.name},
		fields=["name", "parent", "transaction_type", "qty", "uom", "remarks", "creation", "idx"],
		order_by="creation asc, idx asc, name asc",
	)


def _batch_quantities(sle):
	if sle.serial_and_batch_bundle:
		entries = frappe.get_all(
			"Serial and Batch Entry", filters={"parent": sle.serial_and_batch_bundle},
			fields=["batch_no", "qty"], order_by="idx asc",
		)
		quantities = {}
		for entry in entries:
			if entry.batch_no:
				quantities[entry.batch_no] = quantities.get(entry.batch_no, 0) + abs(flt(entry.qty))
		return quantities
	return {sle.batch_no: abs(flt(sle.actual_qty))} if sle.batch_no else {}


def _movements(doc, row):
	entries = frappe.get_all(
		"Stock Ledger Entry",
		filters={"voucher_type": doc.doctype, "voucher_no": doc.name,
			"voucher_detail_no": row.name, "is_cancelled": 0},
		fields=["warehouse", "actual_qty", "batch_no", "serial_and_batch_bundle"],
		order_by="creation asc, name asc",
	)
	result = {}
	for entry in entries:
		if not flt(entry.actual_qty):
			continue
		for batch, qty in _batch_quantities(entry).items():
			key = (entry.warehouse, batch)
			result[key] = result.get(key, 0) + (qty if entry.actual_qty > 0 else -qty)
	return result


def _open_lots(item, warehouse, batch):
	# A stable order and row locks prevent two cashiers consuming the same balance.
	return frappe.db.sql(
		"""select name from `tabDispensing Lot`
		where item=%s and warehouse=%s and batch_no=%s
		and status in ('Active', 'Partially Sold') and remaining_qty > 0
		order by creation asc, name asc for update""",
		(item, warehouse, batch), as_dict=True,
	)


def _allocate(item, warehouse, batch, stock_qty, selected=None):
	remaining = lots.stock_qty_to_dispensing_qty(stock_qty, item)
	allocation = []
	entries = _open_lots(item, warehouse, batch)
	if selected:
		entries = [entry for entry in entries if entry.name in selected]
	for entry in entries:
		lot = frappe.get_doc("Dispensing Lot", entry.name, for_update=True)
		qty = min(remaining, flt(lot.remaining_qty))
		if qty > lots.QTY_TOLERANCE:
			allocation.append((lot, qty))
		remaining = flt(remaining - qty, 6)
		if remaining <= lots.QTY_TOLERANCE:
			return allocation
	frappe.throw(_("Not enough dispensing lots for item {0}, batch {1}, warehouse {2}. "
		"Missing {3} units. Reconcile the lot balance first.").format(item, batch, warehouse, remaining))


def _create_counted_lots(doc, row, warehouse, batch, stock_qty, serials=None):
	pack_size, uom = lots.get_pack_size_and_uom(row.item_code)
	qty = lots.stock_qty_to_dispensing_qty(stock_qty, row.item_code)
	count = max(1, math.ceil(flt(stock_qty, 6)))
	if serials:
		count = len(serials)
	for index in range(count):
		amount = qty if index == count - 1 else min(qty, pack_size)
		if amount <= lots.QTY_TOLERANCE:
			break
		serial = serials[index] if serials else frappe.generate_hash(length=14).upper()
		if frappe.db.exists("Dispensing Lot", {"serial_no": serial}):
			frappe.throw(_("Dispensing lot serial {0} is already active in another scope.").format(serial))
		lot = frappe.get_doc({
			"doctype": "Dispensing Lot", "naming_series": "DL-.YYYY.-",
			"item": row.item_code, "batch_no": batch, "warehouse": warehouse,
			"serial_no": serial, "uom": uom, "initial_qty": amount,
			"source_doctype": doc.doctype, "source_document": doc.name,
		})
		# A retired lot can still have this serial as its document name.
		lot.insert(ignore_permissions=True, set_name="DL-" + frappe.generate_hash(length=14))
		_record(lot, doc, row, "Transfer", 0, created=True, created_serial=serial)
		qty = flt(qty - amount, 6)
	if qty > lots.QTY_TOLERANCE:
		frappe.throw(_("The scanned dispensing lots do not cover the counted quantity."))


def process_stock_entry(doc):
	"""Use posted stock quantities/batches for every source and destination line."""
	for row in doc.items:
		if not lots.item_requires_dispensing_lot(row.item_code) or _recorded(doc, row):
			continue
		movements = _movements(doc, row)
		selected = lots.resolve_dispensing_lot_names_from_field(row.get(lots.DISPENSING_LOT_FIELD))
		for (warehouse, batch), stock_qty in movements.items():
			if stock_qty >= 0:
				continue
			for lot, qty in _allocate(row.item_code, warehouse, batch, -stock_qty, selected):
				destination = row.get("t_warehouse")
				if destination and movements.get((destination, batch), 0) > 0:
					split = qty < flt(lot.remaining_qty) - lots.QTY_TOLERANCE
					if split:
						lots._split_dispensing_lot_on_material_transfer(
							doc, row, lot, lot.serial_no or lot.name, qty,
							destination, warehouse, doc.posting_date,
						)
					else:
						lot.warehouse = destination
					_record(lot, doc, row, "Transfer", 0, source=warehouse, target=destination, split=split)
				else:
					_record(lot, doc, row, "Out", qty)
		for (warehouse, batch), stock_qty in movements.items():
			if stock_qty > 0 and not any(b == batch and q < 0 for (w, b), q in movements.items()):
				_create_counted_lots(doc, row, warehouse, batch, stock_qty, lots._serials_from_stock_row(row))


def process_unselected_sales_row(doc, row):
	if not lots.item_requires_dispensing_lot(row.item_code) or _recorded(doc, row):
		return
	for (warehouse, batch), stock_qty in _movements(doc, row).items():
		if stock_qty < 0:
			for lot, qty in _allocate(row.item_code, warehouse, batch, -stock_qty):
				_record(lot, doc, row, "Out", qty)
		elif stock_qty > 0:
			_create_counted_lots(doc, row, warehouse, batch, stock_qty)


def process_reconciliation(doc):
	"""A count replaces the complete item/warehouse/batch lot balance."""
	seen = set()
	for row in doc.items:
		if not lots.item_requires_dispensing_lot(row.item_code) or _recorded(doc, row):
			continue
		warehouse = row.get("warehouse") or doc.get("set_warehouse")
		counts = {row.batch_no: flt(row.qty)} if row.get("batch_no") else {}
		if row.get("serial_and_batch_bundle"):
			counts = _batch_quantities(frappe._dict(
				serial_and_batch_bundle=row.serial_and_batch_bundle, batch_no=None, actual_qty=0))
		if row.get("current_serial_and_batch_bundle") and (not counts or row.get("reconcile_all_serial_batch")):
			previous = _batch_quantities(frappe._dict(
				serial_and_batch_bundle=row.current_serial_and_batch_bundle, batch_no=None, actual_qty=0))
			for batch in previous:
				counts.setdefault(batch, 0)
		if row.get("reconcile_all_serial_batch"):
			for batch in frappe.get_all("Dispensing Lot", filters={
				"item": row.item_code, "warehouse": warehouse, "remaining_qty": [">", 0],
			}, pluck="batch_no"):
				if batch:
					counts.setdefault(batch, 0)
		if not counts:
			frappe.throw(_("Row {0}: a batch is required to reconcile dispensing lots.").format(row.idx))
		serials = lots._serials_from_stock_row(row)
		if serials and len(counts) != 1:
			frappe.throw(_("Use one batch per row when scanning dispensing lots."))
		for batch, stock_qty in counts.items():
			scope = (row.item_code, warehouse, batch)
			if scope in seen:
				frappe.throw(_("Use one reconciliation row per item, warehouse and batch."))
			seen.add(scope)
			for entry in _open_lots(*scope):
				lot = frappe.get_doc("Dispensing Lot", entry.name, for_update=True)
				serial = lot.serial_no
				lot.serial_no = None
				_record(lot, doc, row, "Out", lot.remaining_qty, retired_serial=serial)
			if stock_qty > 0:
				_create_counted_lots(doc, row, warehouse, batch, stock_qty, serials)


def reverse_movements(doc):
	"""Reverse precisely the recorded amounts, including auto-selected lots."""
	transactions = _transactions(doc)
	reversed_names = {(_metadata(t) or {}).get("reverses") for t in transactions}
	for transaction in reversed(transactions):
		metadata = _metadata(transaction)
		if not metadata or metadata.get("reverses") or transaction.name in reversed_names:
			continue
		lot = frappe.get_doc("Dispensing Lot", transaction.parent, for_update=True)
		row = frappe._dict(name=metadata["row"])
		if metadata.get("created"):
			# Do not cancel a count/receipt after its new lots were used elsewhere.
			if any(
				(t.reference_name != doc.name or t.reference_doctype != doc.doctype)
				and frappe.db.get_value(t.reference_doctype, t.reference_name, "docstatus") != 2
				for t in lot.transactions if t.reference_doctype and t.reference_name
			):
				frappe.throw(_("Lot {0} has later movements. Reverse those first.").format(lot.name))
			lot.serial_no = None
			_record(lot, doc, row, "Out", lot.remaining_qty, reverses=transaction.name)
		elif "source" in metadata:
			expected_warehouse = metadata["source"] if metadata.get("split") else metadata["target"]
			if lot.warehouse != expected_warehouse:
				frappe.throw(_("Lot {0} has moved again. Reverse the later transfer first.").format(lot.name))
			lots._reverse_split_transfer(doc, lot, metadata["source"], doc.posting_date)
			lot.warehouse = metadata["source"]
			_record(lot, doc, row, "Transfer", 0, reverses=transaction.name)
		else:
			if metadata.get("retired_serial"):
				lot.serial_no = metadata["retired_serial"]
			_record(lot, doc, row, "In" if transaction.transaction_type == "Out" else "Out",
				transaction.qty, reverses=transaction.name)
