// Runs inside __list_js, before later apps (including ERPNext) assign
// frappe.listview_settings["Purchase Invoice"]. Defer until that assignment
// has finished, then extend the object in place so status colours and
// bulk actions stay intact.
setTimeout(() => {
	const settings = frappe.listview_settings["Purchase Invoice"];
	if (!settings || settings.__attachment_indicator) return;
	settings.__attachment_indicator = true;

	const previous_onload = settings.onload;
	settings.onload = function (listview) {
		if (previous_onload) previous_onload.apply(this, arguments);
		hook_attachment_rerender(listview);
	};

	const previous_refresh = settings.refresh;
	settings.refresh = function (listview) {
		if (previous_refresh) previous_refresh.apply(this, arguments);
		hook_attachment_rerender(listview);
		load_attachment_counts(listview);
	};
}, 0);

function hook_attachment_rerender(listview) {
	["render_list", "render_virtual_rows"].forEach((method) => {
		const current = listview[method];
		if (typeof current !== "function" || current._attachment_wrapped) return;

		const wrapped = function (...args) {
			const out = current.apply(this, args);
			if (this._attachment_counts) {
				paint_attachment_indicators(this, this._attachment_counts);
			}
			return out;
		};
		wrapped._attachment_wrapped = true;
		listview[method] = wrapped;
	});
}

function load_attachment_counts(listview) {
	const names = (listview.data || []).map((doc) => doc.name).filter(Boolean);
	if (!names.length) return;

	const key = names.join("\n");
	if (listview._attachment_key === key && listview._attachment_counts) {
		paint_attachment_indicators(listview, listview._attachment_counts);
		return;
	}

	listview._attachment_key = key;
	const seq = (listview._attachment_seq = (listview._attachment_seq || 0) + 1);

	frappe.call({
		method: "beveren_health.beveren_health.utils.list_attachments.attachment_counts",
		args: { doctype: "Purchase Invoice", names },
		callback(r) {
			if (seq !== listview._attachment_seq) return;
			listview._attachment_counts = r.message || {};
			paint_attachment_indicators(listview, listview._attachment_counts);
		},
	});
}

function paint_attachment_indicators(listview, counts) {
	if (!listview.$result) return;
	listview.$result.find(".attachment-indicator").remove();

	Object.keys(counts || {}).forEach((name) => {
		const count = cint(counts[name]);
		if (!count) return;

		const link = listview.$result
			.find(`.list-subject a[data-name="${CSS.escape(name)}"]`)
			.get(0);
		if (!link) return;

		const indicator = document.createElement("span");
		indicator.className = "attachment-indicator";
		indicator.title = __("{0} attachment(s)", [count]);
		indicator.style.marginLeft = "6px";
		indicator.style.color = "var(--text-muted)";
		indicator.innerHTML = frappe.utils.icon("paperclip", "xs");
		link.after(indicator);
	});
}
