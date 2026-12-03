from datetime import date
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

from beveren_health.beveren_health.customize import employee


class TestEmployeeExit(TestCase):
	def setUp(self):
		self.frappe_patch = patch.object(employee, "frappe")
		self.frappe = self.frappe_patch.start()
		self.addCleanup(self.frappe_patch.stop)
		self.date_patch = patch.object(employee, "nowdate", return_value="2026-12-03")
		self.date_patch.start()
		self.addCleanup(self.date_patch.stop)

	def employee_doc(self, status="Active", relieving_date="2026-12-02"):
		return SimpleNamespace(status=status, relieving_date=relieving_date, save=MagicMock())

	def test_past_relieving_date_uses_normal_save_and_is_idempotent(self):
		doc = self.employee_doc()
		self.frappe.get_all.return_value = ["EMP-001"]
		self.frappe.get_doc.return_value = doc

		employee.mark_relieved_employees_as_inactive()
		employee.mark_relieved_employees_as_inactive()

		self.assertEqual(doc.status, "Inactive")
		doc.save.assert_called_once_with(ignore_permissions=True)
		self.frappe.get_all.assert_called_with(
			"Employee",
			filters={"status": "Active", "relieving_date": ["<", date(2026, 12, 3)]},
			pluck="name",
		)

	def test_today_future_missing_date_and_nonactive_employees_are_untouched(self):
		for status, relieving_date in (
			("Active", "2026-12-03"),
			("Active", "2026-12-04"),
			("Active", None),
			("Inactive", "2026-12-02"),
			("Suspended", "2026-12-02"),
			("Left", "2026-12-02"),
		):
			with self.subTest(status=status, relieving_date=relieving_date):
				doc = self.employee_doc(status, relieving_date)
				self.frappe.get_all.return_value = ["EMP-001"]
				self.frappe.get_doc.return_value = doc
				employee.mark_relieved_employees_as_inactive()
				self.assertEqual(doc.status, status)
				doc.save.assert_not_called()

	def test_validation_failure_rolls_back_only_that_employee_and_continues(self):
		blocked = self.employee_doc()
		blocked.save.side_effect = ValueError("Employee validation failed")
		eligible = self.employee_doc()
		self.frappe.get_all.return_value = ["EMP-BLOCKED", "EMP-OK"]
		self.frappe.get_doc.side_effect = [blocked, eligible]

		employee.mark_relieved_employees_as_inactive()

		self.frappe.db.rollback.assert_called_once_with(save_point="relieve_employee")
		self.frappe.log_error.assert_called_once_with(
			title="Could not mark employee EMP-BLOCKED as Inactive",
			message=self.frappe.get_traceback.return_value,
		)
		self.assertEqual(eligible.status, "Inactive")
		eligible.save.assert_called_once_with(ignore_permissions=True)
		self.frappe.db.commit.assert_not_called()
