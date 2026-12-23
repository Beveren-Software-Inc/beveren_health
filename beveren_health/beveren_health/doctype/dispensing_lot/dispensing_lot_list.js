frappe.listview_settings['Dispensing Lot'] = {
	onload(listview) {
		if (!frappe.user.has_role('System Manager')) return;
		listview.page.add_menu_item(__('Dispensing Lot Cleanup'), () => {
			frappe.set_route('dispensing-lot-cleanup');
		});
	},
};
