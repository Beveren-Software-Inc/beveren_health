# Copyright (c) 2026, Beveren Software and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.utils import cstr


@frappe.whitelist()
def attachment_counts(doctype, names):
	"""Return {name: file count} for Purchase Invoices the caller can read."""
	if doctype != "Purchase Invoice":
		frappe.throw(_("Attachments can only be counted for Purchase Invoice."))

	names = frappe.parse_json(names) if isinstance(names, str) else names
	if not isinstance(names, (list, tuple)):
		return {}

	names = [cstr(name) for name in names if name][:500]
	if not names:
		return {}

	visible = frappe.get_list(
		doctype,
		filters={"name": ["in", names]},
		pluck="name",
		limit_page_length=len(names),
	)
	if not visible:
		return {}

	rows = frappe.db.sql(
		"""
		SELECT attached_to_name, COUNT(*) AS cnt
		FROM `tabFile`
		WHERE attached_to_doctype = %(doctype)s
			AND attached_to_name IN %(names)s
		GROUP BY attached_to_name
		""",
		{"doctype": doctype, "names": tuple(visible)},
		as_dict=True,
	)
	return {row.attached_to_name: int(row.cnt) for row in rows}
