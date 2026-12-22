# Copyright (c) 2026, Beveren Software and Contributors
# See license.txt

import frappe
from frappe.tests import UnitTestCase

from beveren_health.beveren_health.customize.dispensing_lot import (
	_next_split_serial,
	_open_stock_document_dispensing_qty,
	_row_stock_qty,
	_stock_row_zeroes_batch,
	compute_dispensing_qty_per_serial,
	round_dispensing_qty,
)

# On IntegrationTestCase, the doctype test records and all
# link-field test record dependencies are recursively loaded
# Use these module variables to add/remove to/from that list
EXTRA_TEST_RECORD_DEPENDENCIES = []  # eg. ["User"]
IGNORE_TEST_RECORD_DEPENDENCIES = []  # eg. ["User"]


class TestDispensingLot(UnitTestCase):
	"""
	Integration tests for DispensingLot.
	Use this class for testing interactions between multiple components.
	"""

	def test_compute_dispensing_qty_per_serial_single_partial(self):
		self.assertEqual(compute_dispensing_qty_per_serial(0.4, ["SN1"], 50), [20.0])

	def test_compute_dispensing_qty_per_serial_two_lots_with_remainder(self):
		self.assertEqual(
			compute_dispensing_qty_per_serial(1.86, ["SN1", "SN2"], 50),
			[50.0, 43.0],
		)

	def test_compute_dispensing_qty_per_serial_many_full_plus_partial(self):
		serials = [f"SN{i}" for i in range(11)]
		result = compute_dispensing_qty_per_serial(10.39, serials, 50)
		self.assertEqual(result[:10], [50.0] * 10)
		self.assertEqual(result[10], 19)

	def test_round_dispensing_qty(self):
		self.assertEqual(round_dispensing_qty(9.99), 10)
		self.assertEqual(round_dispensing_qty(9.80), 10)
		self.assertEqual(round_dispensing_qty(9.79), 9)
		self.assertEqual(round_dispensing_qty(0.79), 0)
		self.assertEqual(round_dispensing_qty(0.80), 1)
		self.assertEqual(round_dispensing_qty(50), 50)
		self.assertEqual(round_dispensing_qty(45.117647), 45)

	def test_round_dispensing_qty_small_fraction_rounds_down_for_units(self):
		# UNIT rounding only — values below 1 round down (e.g. 0.126 is not a whole unit count).
		self.assertEqual(round_dispensing_qty(0.126), 0)

	def test_partial_pack_qty_with_small_conversion_factor(self):
		# 0.767 PACK ÷ 0.017 per UNIT ≈ 45.12 → rounds down to 45
		pack_size = 1 / 0.017
		self.assertEqual(compute_dispensing_qty_per_serial(0.767, ["SN1"], pack_size=pack_size), [45])

	# ─── Zeroed batches (Stock Reconciliation turned down to zero) ────────────────

	def _lot_after_transactions(self, transactions, initial_qty=50, stock_uom="Pack", uom="UNIT"):
		"""An in-memory lot with the transactions, remaining and status recalculated."""
		lot = frappe.get_doc(
			{
				"doctype": "Dispensing Lot",
				"serial_no": "SN-TEST-0001",
				"stock_uom": stock_uom,
				"uom": uom,
				"initial_qty": initial_qty,
				"transactions": [dict(row, posting_date="2026-10-08") for row in transactions],
			}
		)
		lot.set_remaining_qty()
		lot.set_status()
		return lot

	def test_stock_row_zeroes_batch(self):
		reconciliation = frappe._dict(doctype="Stock Reconciliation")

		self.assertTrue(_stock_row_zeroes_batch(reconciliation, frappe._dict(qty=0)))
		self.assertTrue(_stock_row_zeroes_batch(reconciliation, frappe._dict(qty=None)))
		self.assertFalse(_stock_row_zeroes_batch(reconciliation, frappe._dict(qty=5)))
		self.assertFalse(
			_stock_row_zeroes_batch(frappe._dict(doctype="Purchase Receipt"), frappe._dict(qty=0))
		)

	def test_zeroed_batch_lot_goes_inactive_and_keeps_serial(self):
		lot = self._lot_after_transactions(
			[
				{
					"transaction_type": "Out",
					"qty": 50,
					"uom": "UNIT",
					"reference_doctype": "Stock Reconciliation",
					"reference_name": "MAT-RECO-2026-00064",
					"remarks": "Zeroed by Stock Reconciliation MAT-RECO-2026-00064",
				}
			]
		)

		self.assertEqual(lot.remaining_qty, 0.0)
		self.assertEqual(lot.status, "Inactive")
		self.assertEqual(lot.serial_no, "SN-TEST-0001")

	def test_zeroed_batch_lot_without_unit_uom_goes_inactive(self):
		# An item without a UNIT UOM moves the whole pack in the stock UOM.
		lot = self._lot_after_transactions(
			[
				{
					"transaction_type": "Out",
					"qty": 1,
					"uom": "Pack",
					"reference_doctype": "Stock Reconciliation",
					"reference_name": "MAT-RECO-2026-00064",
					"remarks": "Zeroed by Stock Reconciliation MAT-RECO-2026-00064",
				}
			],
			initial_qty=1,
			uom="Pack",
		)

		self.assertEqual(lot.remaining_qty, 0.0)
		self.assertEqual(lot.status, "Inactive")
		self.assertEqual(lot.serial_no, "SN-TEST-0001")

	def test_partially_sold_lot_zeroed_by_reconciliation_goes_inactive(self):
		lot = self._lot_after_transactions(
			[
				{
					"transaction_type": "Out",
					"qty": 10,
					"uom": "UNIT",
					"reference_doctype": "Sales Invoice",
					"reference_name": "SINV-2026-00001",
					"remarks": "Sold",
				},
				{
					"transaction_type": "Out",
					"qty": 40,
					"uom": "UNIT",
					"reference_doctype": "Stock Reconciliation",
					"reference_name": "MAT-RECO-2026-00064",
					"remarks": "Zeroed by Stock Reconciliation MAT-RECO-2026-00064",
				},
			]
		)

		self.assertEqual(lot.remaining_qty, 0.0)
		self.assertEqual(lot.status, "Inactive")

	def test_cancelled_receipt_lot_goes_inactive(self):
		lot = self._lot_after_transactions(
			[
				{
					"transaction_type": "Out",
					"qty": 50,
					"uom": "UNIT",
					"reference_doctype": "Purchase Receipt",
					"reference_name": "MAT-PRE-2026-00001",
					"remarks": "Cancelled MAT-PRE-2026-00001",
				}
			]
		)

		self.assertEqual(lot.remaining_qty, 0.0)
		self.assertEqual(lot.status, "Inactive")
		self.assertEqual(lot.serial_no, "SN-TEST-0001")

	def test_full_pack_sale_is_still_delivered(self):
		lot = self._lot_after_transactions(
			[
				{
					"transaction_type": "Out",
					"qty": 1,
					"uom": "Pack",
					"reference_doctype": "Sales Invoice",
					"reference_name": "SINV-2026-00002",
					"remarks": "Sold",
				}
			],
			initial_qty=1,
		)

		self.assertEqual(lot.remaining_qty, 0.0)
		self.assertEqual(lot.status, "Delivered")
		self.assertIsNone(lot.serial_no)

	def test_pack_sale_after_reconciliation_does_not_resurrect_units(self):
		lot = self._lot_after_transactions([
			{"transaction_type": "Out", "qty": 30, "uom": "UNIT",
			 "reference_doctype": "Stock Reconciliation", "reference_name": "COUNT-OUT"},
			{"transaction_type": "In", "qty": 30, "uom": "UNIT",
			 "reference_doctype": "Stock Reconciliation", "reference_name": "COUNT-IN"},
			{"transaction_type": "Out", "qty": 1, "uom": "Pack",
			 "reference_doctype": "Sales Invoice", "reference_name": "SALE"},
		], initial_qty=30)
		self.assertEqual(lot.remaining_qty, 0)
		self.assertEqual(lot.status, "Delivered")

	def test_small_balance_closes_but_quarter_and_half_units_remain(self):
		for remaining in (0.049, 0.05, 0.25, 0.5):
			lot = self._lot_after_transactions([
				{"transaction_type": "Out", "qty": 30 - remaining, "uom": "UNIT",
				 "reference_doctype": "Sales Invoice", "reference_name": "SALE"},
			], initial_qty=30)
			self.assertAlmostEqual(lot.remaining_qty, 0 if remaining < 0.05 else remaining)
			self.assertEqual(lot.status, "Delivered" if remaining < 0.05 else "Partially Sold")

	def test_full_pack_sale_beats_a_later_receipt_cancellation(self):
		# The customer already took the pack: cancelling the receipt afterwards does not
		# make the lot dispensable again.
		lot = self._lot_after_transactions(
			[
				{
					"transaction_type": "Out",
					"qty": 1,
					"uom": "Pack",
					"reference_doctype": "Sales Invoice",
					"reference_name": "SINV-2026-00003",
					"remarks": "Sold",
				},
				{
					"transaction_type": "Out",
					"qty": 1,
					"uom": "Pack",
					"reference_doctype": "Purchase Receipt",
					"reference_name": "MAT-PRE-2026-00001",
					"remarks": "Cancelled MAT-PRE-2026-00001",
				},
			],
			initial_qty=1,
		)

		self.assertEqual(lot.status, "Delivered")
		self.assertIsNone(lot.serial_no)

	def test_cancelled_return_keeps_a_full_pack_sale_delivered(self):
		lot = self._lot_after_transactions(
			[
				{
					"transaction_type": "Out",
					"qty": 1,
					"uom": "Pack",
					"reference_doctype": "Sales Invoice",
					"reference_name": "SINV-2026-00004",
					"remarks": "Sold",
				},
				{
					"transaction_type": "In",
					"qty": 1,
					"uom": "Pack",
					"reference_doctype": "Sales Invoice",
					"reference_name": "SINV-2026-00005",
					"remarks": "Return SINV-2026-00004",
				},
				{
					"transaction_type": "Out",
					"qty": 1,
					"uom": "Pack",
					"reference_doctype": "Sales Invoice",
					"reference_name": "SINV-2026-00005",
					"remarks": "Cancelled SINV-2026-00005",
				},
			],
			initial_qty=1,
		)

		self.assertEqual(lot.remaining_qty, 0.0)
		self.assertEqual(lot.status, "Delivered")
		self.assertIsNone(lot.serial_no)

	def test_new_count_after_zero_becomes_initial_and_remaining(self):
		# Counted down to zero at 20, then a new reconciliation counts 5.
		# The old zero-out must not reduce that 5.
		lot = self._lot_after_transactions(
			[
				{
					"transaction_type": "Out",
					"qty": 20,
					"uom": "UNIT",
					"reference_doctype": "Stock Reconciliation",
					"reference_name": "MAT-RECO-2026-00079",
					"remarks": "Zeroed by Stock Reconciliation MAT-RECO-2026-00079",
				}
			],
			initial_qty=20,
		)
		self.assertEqual(lot.remaining_qty, 0.0)
		self.assertEqual(_open_stock_document_dispensing_qty(lot), 20.0)

		lot.initial_qty = 5
		lot.append(
			"transactions",
			{
				"transaction_type": "In",
				"qty": 20,
				"uom": "UNIT",
				"reference_doctype": "Stock Reconciliation",
				"reference_name": "MAT-RECO-2026-00080",
				"posting_date": "2026-10-11",
				"remarks": "Received from Stock Reconciliation MAT-RECO-2026-00080",
			},
		)
		lot.set_remaining_qty()
		lot.set_status()

		self.assertEqual(lot.initial_qty, 5.0)
		self.assertEqual(lot.remaining_qty, 5.0)
		self.assertEqual(lot.status, "Active")

	def test_lot_received_again_is_active(self):
		# Reactivation posts an In row with the received quantity, serial restored.
		lot = self._lot_after_transactions(
			[
				{
					"transaction_type": "Out",
					"qty": 50,
					"uom": "UNIT",
					"reference_doctype": "Stock Reconciliation",
					"reference_name": "MAT-RECO-2026-00064",
					"remarks": "Zeroed by Stock Reconciliation MAT-RECO-2026-00064",
				},
				{
					"transaction_type": "In",
					"qty": 50,
					"uom": "UNIT",
					"reference_doctype": "Purchase Receipt",
					"reference_name": "MAT-PRE-2026-00009",
					"remarks": "Received from Purchase Receipt MAT-PRE-2026-00009",
				},
			]
		)

		self.assertEqual(lot.remaining_qty, 50.0)
		self.assertEqual(lot.status, "Active")
		self.assertEqual(lot.serial_no, "SN-TEST-0001")

	# ─── Partial transfer (pack split) ───────────────────────────────────────────

	def test_split_transfer_takes_only_the_moved_units(self):
		# 9 of 30 UNIT moved out: the pack stays where it is with 21 UNIT left.
		lot = self._lot_after_transactions(
			[
				{
					"transaction_type": "Transfer",
					"qty": 9,
					"uom": "UNIT",
					"reference_doctype": "Stock Entry",
					"reference_name": "MAT-STE-2026-00850",
					"remarks": "Split transfer MAT-STE-2026-00850: 9 UNIT moved to Rose Pharmacy Sanad",
				}
			],
			initial_qty=30,
		)

		self.assertEqual(lot.remaining_qty, 21.0)
		self.assertEqual(lot.status, "Partially Sold")
		self.assertEqual(lot.serial_no, "SN-TEST-0001")

	def test_split_transfer_without_unit_uom_takes_stock_qty(self):
		# Items without a UNIT UOM move the split quantity in the stock UOM.
		lot = self._lot_after_transactions(
			[
				{
					"transaction_type": "Transfer",
					"qty": 1,
					"uom": "Pack",
					"reference_doctype": "Stock Entry",
					"reference_name": "MAT-STE-2026-00852",
					"remarks": "Split transfer",
				}
			],
			initial_qty=3,
			uom="Pack",
		)

		self.assertEqual(lot.remaining_qty, 2.0)
		self.assertEqual(lot.status, "Partially Sold")

	def test_whole_pack_transfer_keeps_the_pack_intact(self):
		# A whole-pack transfer moves the lot itself and posts a Transfer row with qty 0.
		lot = self._lot_after_transactions(
			[
				{
					"transaction_type": "Transfer",
					"qty": 0,
					"uom": "UNIT",
					"reference_doctype": "Stock Entry",
					"reference_name": "MAT-STE-2026-00851",
					"remarks": "Transferred from Rose Pharmacy Tashan to Rose Pharmacy Sanad",
				}
			],
			initial_qty=30,
		)

		self.assertEqual(lot.remaining_qty, 30.0)
		self.assertEqual(lot.status, "Active")

	def test_split_transfer_after_units_sold_adds_up(self):
		lot = self._lot_after_transactions(
			[
				{
					"transaction_type": "Out",
					"qty": 10,
					"uom": "UNIT",
					"reference_doctype": "Sales Invoice",
					"reference_name": "SINV-2026-00010",
					"remarks": "Sold",
				},
				{
					"transaction_type": "Transfer",
					"qty": 5,
					"uom": "UNIT",
					"reference_doctype": "Stock Entry",
					"reference_name": "MAT-STE-2026-00853",
					"remarks": "Split transfer",
				},
			],
			initial_qty=30,
		)

		self.assertEqual(lot.remaining_qty, 15.0)
		self.assertEqual(lot.status, "Partially Sold")

	def test_row_stock_qty_prefers_transfer_qty(self):
		# 9 UNIT of a 30 UNIT pack: Stock Entry stores 0.3 PACK in transfer_qty.
		row = frappe._dict(qty=9, transfer_qty=0.3, conversion_factor=0.033333333, stock_qty=0)
		self.assertAlmostEqual(_row_stock_qty(row), 0.3, places=6)

	def test_row_stock_qty_falls_back_to_qty_times_conversion_factor(self):
		row = frappe._dict(qty=9, conversion_factor=0.033333333)
		self.assertAlmostEqual(_row_stock_qty(row), 0.3, places=5)
		self.assertEqual(_row_stock_qty(frappe._dict(qty=2)), 2)
		self.assertEqual(_row_stock_qty(frappe._dict()), 0)

	def test_next_split_serial_suffixes_the_pack_serial(self):
		self.assertEqual(_next_split_serial("SN-TEST-9999"), "SN-TEST-9999-1")
