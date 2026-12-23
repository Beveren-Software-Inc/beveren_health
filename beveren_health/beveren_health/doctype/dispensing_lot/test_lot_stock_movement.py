"""Local-only regression runner. All test fixtures are rolled back."""

import io
import unittest
from unittest.mock import patch

import frappe
from frappe.utils import flt

from beveren_health.beveren_health.customize import dispensing_lot as lots
from beveren_health.beveren_health.customize import lot_stock_movement as movement
from beveren_health.beveren_health.doctype.dispensing_lot.test_dispensing_lot import TestDispensingLot


class TestLotStockMovement(unittest.TestCase):
	def setUp(self):
		frappe.db.savepoint("lot_movement_test")
		self.addCleanup(lambda: frappe.db.rollback(save_point="lot_movement_test"))
		self.token = "LOT-TEST-" + frappe.generate_hash(length=8)
		self.company = frappe.db.get_single_value("Global Defaults", "default_company") or frappe.get_all("Company", pluck="name")[0]
		self.warehouses = []
		for suffix in ("A", "B"):
			warehouse = frappe.get_doc({"doctype": "Warehouse", "warehouse_name": self.token + suffix,
				"company": self.company, "is_group": 0}).insert(ignore_permissions=True)
			self.warehouses.append(warehouse.name)
		for uom in ("PACK", "UNIT"):
			if not frappe.db.exists("UOM", uom):
				frappe.get_doc({"doctype": "UOM", "uom_name": uom}).insert(ignore_permissions=True)
		self.item = frappe.get_doc({"doctype": "Item", "item_code": self.token, "item_name": self.token,
			"item_group": frappe.get_all("Item Group", filters={"is_group": 0}, pluck="name")[0],
			"stock_uom": "PACK", "has_batch_no": 1, "custom_has_dispense_lot": 1,
			"uoms": [{"uom": "PACK", "conversion_factor": 1}, {"uom": "UNIT", "conversion_factor": 0.1}],
		}).insert(ignore_permissions=True)
		self.batch = frappe.get_doc({"doctype": "Batch", "batch_id": self.token, "item": self.item.name,
			"expiry_date": frappe.utils.add_years(frappe.utils.today(), 2)}).insert(ignore_permissions=True)

	def lot(self, serial, qty=10, warehouse=None):
		return frappe.get_doc({"doctype": "Dispensing Lot", "naming_series": "DL-.YYYY.-",
			"item": self.item.name, "batch_no": self.batch.name,
			"warehouse": warehouse or self.warehouses[0], "serial_no": self.token + serial,
			"initial_qty": qty, "uom": "UNIT"}).insert(ignore_permissions=True)

	def doc(self, doctype="Stock Entry", **values):
		doc = frappe.get_doc(dict(doctype=doctype, name=self.token + doctype, posting_date=frappe.utils.today(),
			items=[frappe._dict(name=self.token + "row", idx=1, item_code=self.item.name,
				batch_no=self.batch.name, warehouse=self.warehouses[0], s_warehouse=self.warehouses[0],
				t_warehouse=self.warehouses[1], qty=1, **values)]))
		doc.db_insert()
		for row in doc.items:
			row.db_insert()
		return doc

	def total(self, warehouse):
		return sum(flt(q) for q in frappe.get_all("Dispensing Lot", filters={"item": self.item.name,
			"warehouse": warehouse, "status": ["in", ["Active", "Partially Sold"]]}, pluck="remaining_qty"))

	def test_transfer_fifo_split_multiple_lines_and_cancel(self):
		old = self.lot("OLD", qty=5)
		new = self.lot("NEW")
		doc = self.doc()
		doc.append("items", dict(doc.items[0].as_dict(), name=self.token + "row2", idx=2))
		with patch.object(movement, "_movements", return_value={
			(self.warehouses[0], self.batch.name): -0.4,
			(self.warehouses[1], self.batch.name): 0.4,
		}):
			movement.process_stock_entry(doc)
			movement.process_stock_entry(doc)  # Repeated event must not duplicate.
		self.assertEqual(self.total(self.warehouses[0]), 7)
		self.assertEqual(self.total(self.warehouses[1]), 8)
		self.assertEqual(frappe.get_doc("Dispensing Lot", old.name).warehouse, self.warehouses[1])
		self.assertEqual(frappe.get_doc("Dispensing Lot", new.name).remaining_qty, 7)
		movement.reverse_movements(doc)
		movement.reverse_movements(doc)
		self.assertEqual(self.total(self.warehouses[0]), 15)
		self.assertEqual(self.total(self.warehouses[1]), 0)

	def test_reconciliation_replaces_lots_and_cancel_restores_serials(self):
		old = self.lot("OLD")
		other = self.lot("OTHER")
		doc = self.doc("Stock Reconciliation", custom_dispensing_lot=old.name)
		movement.process_reconciliation(doc)
		movement.process_reconciliation(doc)
		self.assertEqual(self.total(self.warehouses[0]), 10)
		self.assertEqual(frappe.get_doc("Dispensing Lot", other.name).status, "Inactive")
		movement.reverse_movements(doc)
		movement.reverse_movements(doc)
		self.assertEqual(self.total(self.warehouses[0]), 20)
		self.assertEqual(frappe.get_doc("Dispensing Lot", old.name).serial_no, old.serial_no)

	def test_unselected_sales_and_cancel(self):
		self.lot("OLD")
		for doctype in ("Sales Invoice", "Delivery Note"):
			doc = self.doc(doctype)
			with patch.object(movement, "_movements", return_value={(self.warehouses[0], self.batch.name): -0.25}):
				movement.process_unselected_sales_row(doc, doc.items[0])
				movement.process_unselected_sales_row(doc, doc.items[0])
			self.assertEqual(self.total(self.warehouses[0]), 7.5)
			movement.reverse_movements(doc)
			self.assertEqual(self.total(self.warehouses[0]), 10)

	def test_fifo_never_uses_another_batch_or_warehouse(self):
		self.lot("OTHER-WH", warehouse=self.warehouses[1])
		with self.assertRaises(frappe.ValidationError):
			movement._allocate(self.item.name, self.warehouses[0], self.batch.name, 1)

	def test_real_stock_entry_submit_and_cancel(self):
		receipt = self.entry(to_warehouse=self.warehouses[0], qty=2, rate=1)
		self.assertEqual(self.total(self.warehouses[0]), 20)
		transfer = self.entry(from_warehouse=self.warehouses[0], to_warehouse=self.warehouses[1], qty=0.5)
		self.assertEqual(self.total(self.warehouses[0]), 15)
		self.assertEqual(self.total(self.warehouses[1]), 5)
		transfer.cancel()
		self.assertEqual(self.total(self.warehouses[0]), 20)
		self.assertEqual(self.total(self.warehouses[1]), 0)
		receipt.cancel()
		self.assertEqual(self.total(self.warehouses[0]), 0)

	def submit(self, doc):
		doc.cost_center = frappe.get_all("Cost Center", filters={"company": self.company, "is_group": 0}, pluck="name")[0]
		if doc.meta.has_field("department"):
			doc.department = frappe.get_all("Department", filters={"is_group": 0}, pluck="name")[0]
		return doc.insert(ignore_permissions=True).submit()

	def entry(self, **kwargs):
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
		return self.submit(make_stock_entry(item_code=self.item.name, company=self.company,
			batch_no=self.batch.name, do_not_save=True, **kwargs))

	def test_real_reconciliation_and_material_issue(self):
		self.entry(to_warehouse=self.warehouses[0], qty=3, rate=1)
		reconciliation = frappe.get_doc({"doctype": "Stock Reconciliation", "company": self.company,
			"purpose": "Stock Reconciliation", "posting_date": frappe.utils.today(),
			"posting_time": frappe.utils.nowtime(), "set_posting_time": 1,
			"expense_account": frappe.db.get_value("Company", self.company, "stock_adjustment_account"),
			"items": [{"item_code": self.item.name, "warehouse": self.warehouses[0], "qty": 2,
				"valuation_rate": 1, "batch_no": self.batch.name, "use_serial_batch_fields": 1,
				"reconcile_all_serial_batch": 0}],
		})
		self.submit(reconciliation)
		self.assertEqual(self.total(self.warehouses[0]), 20)
		issue = self.entry(from_warehouse=self.warehouses[0], qty=0.25)
		self.assertEqual(self.total(self.warehouses[0]), 17.5)
		issue.cancel()
		self.assertEqual(self.total(self.warehouses[0]), 20)
		reconciliation.cancel()
		self.assertEqual(self.total(self.warehouses[0]), 30)

	def test_rebuilt_lot_pack_sale_cancel_preserves_serial(self):
		self.lot("OLD")
		count = self.doc("Stock Reconciliation")
		movement.process_reconciliation(count)
		lot = frappe.get_doc("Dispensing Lot", frappe.get_all("Dispensing Lot", filters={
			"item": self.item.name, "status": "Active"}, pluck="name")[0])
		serial = lot.serial_no
		invoice = self.doc("Sales Invoice", custom_dispensing_lot=lot.name, uom="PACK", stock_qty=1)
		invoice.update_stock = 1
		lots.process_sales_invoice_dispensing_lots(invoice)
		self.assertEqual(self.total(self.warehouses[0]), 0)
		lots.reverse_sales_invoice_dispensing_lots(invoice)
		self.assertEqual(self.total(self.warehouses[0]), 10)
		self.assertEqual(frappe.get_doc("Dispensing Lot", lot.name).serial_no, serial)

	def test_selected_lot_repeated_invoice_lines_are_each_consumed_once(self):
		lot = self.lot("OLD")
		invoice = self.doc("Sales Invoice", custom_dispensing_lot=lot.name, uom="UNIT", stock_qty=0.1)
		invoice.update_stock = 1
		invoice.append("items", dict(invoice.items[0].as_dict(), name=self.token + "row2", idx=2))
		lots.process_sales_invoice_dispensing_lots(invoice)
		lots.process_sales_invoice_dispensing_lots(invoice)
		self.assertEqual(self.total(self.warehouses[0]), 8)
		lots.reverse_sales_invoice_dispensing_lots(invoice)
		lots.reverse_sales_invoice_dispensing_lots(invoice)
		self.assertEqual(self.total(self.warehouses[0]), 10)

	def test_zero_count_and_cancel(self):
		self.lot("OLD")
		doc = self.doc("Stock Reconciliation")
		doc.items[0].qty = 0
		movement.process_reconciliation(doc)
		self.assertEqual(self.total(self.warehouses[0]), 0)
		movement.reverse_movements(doc)
		self.assertEqual(self.total(self.warehouses[0]), 10)

	def test_selected_transfer_respects_selected_lot(self):
		old = self.lot("OLD")
		selected = self.lot("NEW")
		doc = self.doc(custom_dispensing_lot=selected.name)
		with patch.object(movement, "_movements", return_value={
			(self.warehouses[0], self.batch.name): -1,
			(self.warehouses[1], self.batch.name): 1,
		}):
			movement.process_stock_entry(doc)
		self.assertEqual(frappe.get_doc("Dispensing Lot", old.name).warehouse, self.warehouses[0])
		self.assertEqual(frappe.get_doc("Dispensing Lot", selected.name).warehouse, self.warehouses[1])

	def set_unit_factor(self, factor):
		row = next(row for row in self.item.uoms if row.uom == "UNIT")
		frappe.db.set_value("UOM Conversion Detail", row.name, "conversion_factor", factor)
		frappe.clear_document_cache("Item", self.item.name)
		self.addCleanup(frappe.clear_document_cache, "Item", self.item.name)

	def test_rounded_unit_factor_keeps_whole_pack_quantities(self):
		for factor, pack_size in ((0.033333333, 30), (0.035714286, 28), (0.000833333, 1200)):
			with self.subTest(pack_size=pack_size):
				self.set_unit_factor(factor)
				self.assertEqual(lots.get_pack_size_and_uom(self.item.name), (pack_size, "UNIT"))
				for packs in (1, 7, 100):
					self.assertEqual(lots.stock_qty_to_dispensing_qty(packs, self.item.name), packs * pack_size)
				self.assertEqual(lots.stock_qty_to_dispensing_qty(factor, self.item.name), 1)
		# A factor that is not a rounded 1/n is left alone.
		self.set_unit_factor(0.4)
		self.assertEqual(lots.stock_qty_to_dispensing_qty(1, self.item.name), 2.5)

	def test_whole_pack_transfer_with_rounded_unit_factor(self):
		self.set_unit_factor(0.033333333)
		stock = [self.lot(str(index), qty=30) for index in range(9)]
		for scanned in (True, False):
			with self.subTest(scanned=scanned):
				frappe.db.savepoint("pack_transfer")
				values = {"custom_dispensing_lot": "\n".join(lot.name for lot in stock[:7])} if scanned else {}
				doc = self.doc(**values)
				with patch.object(movement, "_movements", return_value={
					(self.warehouses[0], self.batch.name): -7,
					(self.warehouses[1], self.batch.name): 7,
				}):
					movement.process_stock_entry(doc)
				# Exact: no sliver may be taken from an eighth lot.
				self.assertEqual(self.total(self.warehouses[0]), 60)
				self.assertEqual(self.total(self.warehouses[1]), 210)
				frappe.db.rollback(save_point="pack_transfer")

	def test_real_sales_invoice_delivery_note_and_billing_only_invoice(self):
		self.entry(to_warehouse=self.warehouses[0], qty=3, rate=1)
		customer = frappe.get_doc({"doctype": "Customer", "customer_name": self.token,
			"customer_type": "Individual",
			"customer_group": frappe.get_all("Customer Group", filters={"is_group": 0}, pluck="name")[0],
			"territory": frappe.get_all("Territory", filters={"is_group": 0}, pluck="name")[0],
		}).insert(ignore_permissions=True)

		def sale(doctype, update_stock=0, delivery=None):
			company = frappe.get_doc("Company", self.company)
			doc = frappe.get_doc({"doctype": doctype, "company": self.company,
				"customer": customer.name, "currency": company.default_currency,
				"posting_date": frappe.utils.today(), "due_date": frappe.utils.today(),
				"update_stock": update_stock, "debit_to": company.default_receivable_account,
				"items": [{"item_code": self.item.name, "warehouse": self.warehouses[0],
					"qty": 0.25, "rate": 1, "uom": "PACK", "conversion_factor": 1,
					"use_serial_batch_fields": 1, "batch_no": self.batch.name if not delivery else None,
					"income_account": company.default_income_account,
					"expense_account": company.default_expense_account,
					"delivery_note": delivery.name if delivery else None,
					"dn_detail": delivery.items[0].name if delivery else None}],
			})
			return self.submit(doc)

		invoice = sale("Sales Invoice", update_stock=1)
		self.assertEqual(self.total(self.warehouses[0]), 27.5)
		invoice.cancel()
		self.assertEqual(self.total(self.warehouses[0]), 30)
		delivery = sale("Delivery Note")
		self.assertEqual(self.total(self.warehouses[0]), 27.5)
		billing = sale("Sales Invoice", delivery=delivery)
		self.assertEqual(self.total(self.warehouses[0]), 27.5)
		billing.cancel()
		delivery.reload()
		delivery.cancel()
		self.assertEqual(self.total(self.warehouses[0]), 30)


def run_local_checks():
	if not frappe.local.site.endswith(".localhost"):
		raise RuntimeError("This runner is restricted to local sites")
	previous_user = frappe.session.user
	frappe.set_user("Administrator")
	try:
		suite = unittest.TestSuite([
			unittest.defaultTestLoader.loadTestsFromTestCase(TestDispensingLot),
			unittest.defaultTestLoader.loadTestsFromTestCase(TestLotStockMovement),
		])
		output = io.StringIO()
		result = unittest.TextTestRunner(stream=output, verbosity=1).run(suite)
		if not result.wasSuccessful():
			print(output.getvalue())
			raise AssertionError(f"Failed: {len(result.failures)} failures, {len(result.errors)} errors")
		return {"passed": result.testsRun, "fixtures": "rolled back"}
	finally:
		frappe.set_user(previous_user)


def prepare_local_demo():
	if not frappe.local.site.endswith(".localhost"):
		raise RuntimeError("Local only")
	case = TestLotStockMovement()
	case.setUp()
	receipt = case.entry(to_warehouse=case.warehouses[0], qty=3, rate=1)
	count = frappe.get_doc({"doctype": "Stock Reconciliation", "company": case.company,
		"purpose": "Stock Reconciliation", "posting_date": frappe.utils.today(),
		"expense_account": frappe.db.get_value("Company", case.company, "stock_adjustment_account"),
		"cost_center": receipt.cost_center,
		"items": [{"item_code": case.item.name, "warehouse": case.warehouses[0], "qty": 2,
			"valuation_rate": 1, "batch_no": case.batch.name, "use_serial_batch_fields": 1,
			"reconcile_all_serial_batch": 0}],
	}).insert(ignore_permissions=True)
	return {"item": case.item.name, "batch": case.batch.name, "source": case.warehouses[0],
		"target": case.warehouses[1], "receipt": receipt.name, "draft_count": count.name,
		"before": "3 PACK = 30 UNIT", "after_submitting_count": "2 PACK = 20 UNIT"}
