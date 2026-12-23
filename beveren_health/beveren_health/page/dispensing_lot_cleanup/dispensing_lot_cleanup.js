frappe.pages['dispensing-lot-cleanup'].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __('Dispensing Lot Cleanup'), single_column: true });
	if (!frappe.user.has_role('System Manager')) {
		$(page.body).append($('<div class="alert alert-danger">').text(__('Only the System Manager role can access this page.')));
		return;
	}
	const api = 'beveren_health.beveren_health.page.dispensing_lot_cleanup.dispensing_lot_cleanup';
	let approvals = {}, busy = false, ready = false, generation = 0, history = [], index = -1;
	let bulkState = null, bulkTimer = null, bulkEpoch = 0;
	const fields = {};
	const content = $(`<div class="lot-cleanup-content">
		<style>
		.lot-cleanup-content{padding:24px;color:var(--text-color)}
		.lot-cleanup-content .lc-intro{margin-bottom:20px}
		.lot-cleanup-content .lc-intro h4{font-size:16px;font-weight:600;margin:0 0 6px}
		.lot-cleanup-content .lc-description,.lot-cleanup-content .lc-help{color:var(--text-muted);font-size:12px;line-height:1.6}
		.lot-cleanup-content .lc-card{border:1px solid var(--border-color);border-radius:10px;background:var(--card-bg);padding:18px;margin-bottom:20px}
		.lot-cleanup-content .lc-filter-heading{display:flex;justify-content:space-between;margin-bottom:12px;font-weight:600}
		.lot-cleanup-content .lc-filter-heading small{font-weight:400;color:var(--text-muted)}
		.lot-cleanup-content .lot-cleanup-summary{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:16px;margin-bottom:16px}
		.lot-cleanup-content .lc-stat{padding:16px 20px;border:1px solid var(--border-color);border-radius:10px;background:var(--card-bg)}
		.lot-cleanup-content .lc-stat span{display:block;font-size:12px;color:var(--text-muted);margin-bottom:6px}
		.lot-cleanup-content .lc-stat strong{font-size:26px;font-weight:600;line-height:1.2}
		.lot-cleanup-content .lc-count-eligible{color:var(--green-600,#16794b)}
		.lot-cleanup-content .lc-count-review{color:var(--orange-600,#a9640b)}
		.lot-cleanup-content .lot-cleanup-progress{font-size:12px;color:var(--text-muted);min-height:20px;margin-bottom:12px}
		.lot-cleanup-content .lot-cleanup-results{border:1px solid var(--border-color);border-radius:10px}
		.lot-cleanup-content .lc-table{width:100%;min-width:1000px;border-collapse:collapse;font-size:12px;margin:0}
		.lot-cleanup-content .lc-table th{background:var(--subtle-fg);padding:13px 14px;border-bottom:1px solid var(--border-color);font-weight:600;white-space:nowrap}
		.lot-cleanup-content .lc-table td{padding:16px 14px;border-bottom:1px solid var(--border-color);vertical-align:top;line-height:1.6}
		.lot-cleanup-content .lc-table tr:last-child td{border-bottom:0}
		.lot-cleanup-content .lc-table tbody tr:hover{background:var(--subtle-fg)}
		.lot-cleanup-content .lc-lot{max-width:180px;overflow-wrap:anywhere;font-family:var(--font-stack-monospace,monospace)}
		.lot-cleanup-content .lc-scope{max-width:240px;overflow-wrap:anywhere}
		.lot-cleanup-content .lc-scope small{display:block;color:var(--text-muted);margin-top:3px}
		.lot-cleanup-content .lc-quantity{font-variant-numeric:tabular-nums;font-size:14px;font-weight:600;white-space:nowrap}
		.lot-cleanup-content .lc-status{display:block;color:var(--text-muted);font-size:11px;margin-top:4px}
		.lot-cleanup-content .lc-unit{color:var(--text-muted);font-size:11px;margin-left:4px}
		.lot-cleanup-content .lc-badge{display:inline-block;border-radius:20px;padding:3px 9px;font-size:11px;font-weight:600;margin-bottom:7px}
		.lot-cleanup-content .lc-eligible{background:var(--green-100,#e7f5ec);color:var(--green-700,#176b40)}
		.lot-cleanup-content .lc-review{background:var(--orange-100,#fff3dc);color:var(--orange-700,#915500)}
		.lot-cleanup-content .lc-reason{max-width:270px;color:var(--text-muted)}
		.lot-cleanup-content .lot-cleanup-pagination{display:flex;justify-content:space-between;align-items:center;gap:16px;margin:16px 0 8px;flex-wrap:wrap}
		.lot-cleanup-content .lc-page-controls{display:flex;align-items:center;gap:12px}
		.lot-cleanup-content .lot-cleanup-page{font-size:12px;color:var(--text-muted)}
		.lot-cleanup-content .lot-cleanup-apply{display:flex;justify-content:space-between;align-items:center;gap:24px;margin-top:22px}
		.lot-cleanup-content .lc-action-title{font-size:14px;font-weight:600;margin-bottom:4px}
		.lot-cleanup-content .lc-action-note{max-width:700px;color:var(--text-muted);font-size:12px;margin-bottom:10px}
		.lot-cleanup-content .lc-acknowledgement{font-size:12px;margin:0;display:flex;gap:8px;align-items:center;font-weight:400}
		.lot-cleanup-content .lot-cleanup-submit{white-space:nowrap}
		.lot-cleanup-content .lc-empty{padding:36px;text-align:center;color:var(--text-muted)}
		@media(max-width:700px){.lot-cleanup-content{padding:16px}.lot-cleanup-content .lot-cleanup-summary{gap:8px}.lot-cleanup-content .lc-stat{padding:12px}.lot-cleanup-content .lot-cleanup-apply{align-items:flex-start;flex-direction:column}.lot-cleanup-content .lc-filter-heading{display:block}}
		</style>
		<div class="lc-intro"><h4></h4><div class="lc-description"></div></div>
		<div class="lc-card"><div class="lc-filter-heading"><span></span><small></small></div><div class="row lot-cleanup-filters"></div></div>
		<div class="lot-cleanup-summary" aria-live="polite">
			<div class="lc-stat"><span class="lc-label-attention"></span><strong class="lc-count-attention">—</strong></div>
			<div class="lc-stat"><span class="lc-label-eligible"></span><strong class="lc-count-eligible">—</strong></div>
			<div class="lc-stat"><span class="lc-label-review"></span><strong class="lc-count-review">—</strong></div>
		</div>
		<div class="lot-cleanup-progress" role="status"></div>
		<div class="lc-card lc-bulk-selection">
			<label class="lc-acknowledgement"><input type="checkbox" class="lc-select-all-eligible"> <strong class="lc-select-all-label"></strong></label>
			<div class="lc-help lc-bulk-status" role="status" style="margin-top:8px"></div>
			<button class="btn btn-default btn-xs lc-bulk-retry" hidden></button>
		</div>
		<div class="lot-cleanup-results table-responsive"></div>
		<div class="lot-cleanup-pagination">
			<span class="lot-cleanup-page"></span><div class="lc-page-controls"><button class="btn btn-default btn-sm lot-cleanup-prev" disabled></button>
			<button class="btn btn-default btn-sm lot-cleanup-next" disabled></button></div>
		</div>
		<div class="lc-help lc-pagination-help"></div>
		<div class="lc-card lot-cleanup-apply">
			<div><div class="lc-action-title"></div><div class="lc-action-note"></div>
			<label class="lc-acknowledgement"><input type="checkbox" class="lot-cleanup-confirm" disabled> <span></span></label></div>
			<button class="btn btn-primary lot-cleanup-submit" disabled></button>
		</div></div>`).appendTo(page.body);
	// Keep the action visible before long result tables, including review-only pages.
	content.find('.lot-cleanup-apply').insertBefore(content.find('.lot-cleanup-results'));
	content.find('.lc-intro h4').text(__('Review lot corrections'));
	content.find('.lc-description').text(__('Compare lot history with batch stock before applying corrections. Stock, accounting and transaction history stay unchanged.'));
	content.find('.lc-filter-heading span').text(__('Filter results'));
	content.find('.lc-filter-heading small').text(__('All filters are optional'));
	content.find('.lc-label-attention').text(__('Attention items on this page'));
	content.find('.lc-label-eligible').text(__('Ready for cleanup'));
	content.find('.lc-label-review').text(__('Manual review required'));
	content.find('.lc-pagination-help').text(__('Results are checked in groups of 5 item / warehouse / batch combinations. Matching groups are skipped; the number of lots per page can vary.'));
	content.find('.lc-action-title').text(__('Apply verified corrections'));
	content.find('.lc-select-all-label').text(__('Select all eligible across all matching results'));
	content.find('.lc-bulk-status').text(__('Optional: scan every matching batch group and select verified corrections across all pages. Selecting this does not run cleanup.'));
	content.find('.lc-bulk-retry').text(__('Check status'));
	content.find('.lot-cleanup-prev').text(__('Previous'));
	content.find('.lot-cleanup-next').text(__('Next'));
	content.find('.lot-cleanup-confirm + span').text(__('I reviewed and approve all eligible corrections on this page.'));
	content.find('.lot-cleanup-submit').text(__('Apply Eligible Corrections'));
	const invalidate = () => {
		approvals = {};
		content.find('.lot-cleanup-confirm').prop('checked', false).prop('disabled', true);
		content.find('.lot-cleanup-submit').prop('disabled', true);
		content.find('.lc-action-note').text(__('No verified corrections are available yet. Review the results before applying cleanup.'));
	};
	const navigation = () => {
		content.find('.lot-cleanup-prev').prop('disabled', busy || index <= 0);
		content.find('.lot-cleanup-next').prop('disabled', busy || !(history[index]?.has_more || index < history.length - 1));
	};
	const selectedCount = () => bulkState
		? (bulkState.phase === 'ready' ? Number(bulkState.eligible || 0) : 0)
		: Object.keys(approvals).length;
	const syncAction = () => {
		const count = selectedCount();
		const applying = bulkState && ['apply_queued', 'applying'].includes(bulkState.phase);
		content.find('.lc-select-all-eligible').prop('disabled', Boolean(applying));
		Object.values(fields).forEach(field => field.$input?.prop('disabled', Boolean(applying)));
		content.find('.lot-cleanup-confirm').prop('disabled', !count || busy || applying);
		content.find('.lot-cleanup-submit').prop('disabled', !count || busy || applying || !content.find('.lot-cleanup-confirm').prop('checked'))
			.text(bulkState ? __('Apply all eligible ({0})', [count]) : count ? __('Apply corrections ({0})', [count]) : __('Apply corrections'));
		if (bulkState) {
			content.find('.lot-cleanup-confirm + span').text(__('I reviewed the scan total and approve all eligible corrections across the matching results.'));
			content.find('.lc-action-note').text(bulkState.phase === 'completed'
				? __('Bulk cleanup finished. Refresh to review remaining or skipped items.')
				: bulkState.phase === 'failed' ? __('The bulk job failed. Review its status before starting another scan.')
				: bulkState.phase === 'ready'
				? __('{0} eligible lots selected across all matching results. Manual-review items are excluded. Changes since the scan will be skipped.', [count])
				: __('The bulk selection must finish scanning before cleanup can be approved. No cleanup starts from selecting the checkbox.'));
		} else {
			content.find('.lot-cleanup-confirm + span').text(__('I reviewed and approve all eligible corrections on this page.'));
		}
	};
	const updateBulk = state => {
		bulkState = state;
		const labels = { queued: __('Waiting for a background worker'), preparing: __('Loading lot and batch data'), scanning: __('Scanning'), ready: __('Selection ready'),
			apply_queued: __('Cleanup queued'), applying: __('Applying approved corrections'), completed: __('Cleanup completed'), failed: __('Job failed') };
		let message = __('{0} · Groups: {1}/{2} · Eligible: {3} · Manual review: {4}',
			[labels[state.phase] || state.phase, state.checked_groups, state.total_groups, state.eligible, state.review]);
		if (state.phase === 'completed') message += __(' · Updated: {0} · Skipped: {1}. Refresh results to review remaining items.', [state.updated, state.skipped]);
		if (state.error) message += ` · ${state.error}`;
		if (state.errors?.length) message += ` · ${state.errors[0].reason}`;
		content.find('.lc-bulk-status').text(message);
		content.find('.lc-bulk-retry').prop('hidden', true);
		syncAction();
	};
	const pollBulk = async epoch => {
		if (epoch !== bulkEpoch || !bulkState?.job_id) return;
		try {
			const response = await frappe.call({ method: `${api}.bulk_status`, args: { job_id: bulkState.job_id } });
			if (epoch !== bulkEpoch) return;
			updateBulk(response.message);
			if (!['ready', 'completed', 'failed'].includes(bulkState.phase)) bulkTimer = setTimeout(() => pollBulk(epoch), 2000);
		} catch (error) {
			if (epoch === bulkEpoch) {
				content.find('.lc-bulk-status').text(__('Unable to check the bulk job. Click Check status to retry.'));
				content.find('.lc-bulk-retry').prop('hidden', false);
			}
		}
	};
	const clearBulk = () => {
		if (bulkState && ['apply_queued', 'applying'].includes(bulkState.phase)) return false;
		++bulkEpoch; clearTimeout(bulkTimer); bulkState = null;
		content.find('.lc-select-all-eligible').prop('checked', false);
		content.find('.lc-bulk-status').text(__('Select all eligible to scan across every matching page. No cleanup runs until you approve and apply.'));
		content.find('.lc-bulk-retry').prop('hidden', true);
		syncAction(); return true;
	};
	const escape = value => frappe.utils.escape_html(String(value ?? ''));
	const qty = value => value == null ? '—' : Number(value).toLocaleString(undefined, { maximumFractionDigits: 6 });
	const render = result => {
		invalidate();
		content.find('.lot-cleanup-results').prop('hidden', false);
		const counts = result.counts || {};
		content.find('.lc-count-attention').text(result.rows.length);
		content.find('.lc-count-eligible').text(counts.eligible || 0);
		content.find('.lc-count-review').text(counts.review || 0);
		content.find('.lot-cleanup-progress').text(__('Only lots needing attention are shown.'));
		content.find('.lot-cleanup-page').text(__('Page {0} · Batch groups {1}–{2} of {3}',
			[index + 1, result.total_scopes ? result.page_start + 1 : 0, result.next_start, result.total_scopes]));
		const headers = [__('Dispensing lot'), __('Item / location'), __('Current balance'), __('Proposed balance'), __('Batch stock'), __('Projected lot total'), __('Assessment')];
		const rows = result.rows.map(row => {
			const check = row.batch_check || {};
			const eligible = row.action === 'eligible';
			return `<tr><td class="lc-lot"><a href="/desk/dispensing-lot/${encodeURIComponent(row.name)}" target="_blank" rel="noopener">${escape(row.name)}</a></td>
				<td class="lc-scope"><strong>${escape(row.item || '—')}</strong><small>${escape(row.warehouse || __('Warehouse missing'))}</small><small>${escape(__('Batch: {0}', [row.batch || '—']))}</small></td>
				<td><span class="lc-quantity">${escape(qty(row.before?.remaining_qty))}</span><span class="lc-status">${escape(row.before?.status)}</span></td>
				<td><span class="lc-quantity">${escape(qty(row.after?.remaining_qty))}</span><span class="lc-status">${escape(row.after?.status)}</span></td>
				<td><span class="lc-quantity">${escape(qty(check.batch_stock))}</span><span class="lc-unit">${escape(check.stock_uom)}</span></td>
				<td><span class="lc-quantity">${escape(qty(check.projected_open_lot_stock_qty))}</span><span class="lc-unit">${escape(check.stock_uom)}</span></td>
				<td><span class="lc-badge ${eligible ? 'lc-eligible' : 'lc-review'}">${escape(eligible ? __('Ready for cleanup') : __('Manual review'))}</span><div class="lc-reason">${escape(row.reason)}</div></td></tr>`;
		});
		content.find('.lot-cleanup-results').html(rows.length ? `<table class="lc-table"><thead><tr>${headers.map(h => `<th>${escape(h)}</th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody></table>` : `<div class="lc-empty">${escape(__('No lots needing cleanup were found for these filters.'))}</div>`);
		approvals = result.approvals || {};
		const eligibleCount = Object.keys(approvals).length;
		content.find('.lot-cleanup-confirm').prop('disabled', !eligibleCount);
		content.find('.lot-cleanup-submit').text(eligibleCount ? __('Apply corrections ({0})', [eligibleCount]) : __('Apply corrections'));
		content.find('.lc-action-note').text(eligibleCount
			? __('{0} verified corrections are ready. Confirm your review below to enable cleanup. Current batch stock is checked again when applying.', [eligibleCount])
			: __('Cleanup is unavailable on this page because there are no eligible corrections. Manual-review items need investigation; they cannot be applied automatically.'));
		syncAction();
		navigation();
	};
	const load = async (start = 0, reset = false) => {
		const request = ++generation;
		if (reset) { history = []; index = -1; }
		invalidate(); busy = true; navigation();
		content.find('.lot-cleanup-progress').text(__('Checking lot history and batch stock…'));
		content.find('.lot-cleanup-results').prop('hidden', true);
		const args = { item: fields.item.get_value(), warehouse: fields.warehouse.get_value(), batch: fields.batch.get_value() };
		try {
			let result, cursor = start;
			do {
				const response = await frappe.call({ method: `${api}.candidates`, args: { ...args, start: cursor } });
				if (request !== generation) return;
				result = response.message;
				content.find('.lot-cleanup-progress').text(__('Checked {0} of {1} batch groups…', [result.next_start, result.total_scopes]));
				if (result.has_more && result.next_start <= cursor) throw new Error('Cleanup scan did not advance');
				cursor = result.next_start;
			} while (!result.rows.length && result.has_more);
			result.page_start = start;
			history = history.slice(0, index + 1); history.push(result); index = history.length - 1;
			render(result);
			content.find('.lot-cleanup-results').prop('hidden', false);
		} catch (error) {
			if (request === generation) content.find('.lot-cleanup-progress').text(__('Unable to load cleanup results. Click Refresh to retry.'));
		} finally { if (request === generation) { busy = false; navigation(); syncAction(); } }
	};
	for (const df of [
		{ fieldname: 'item', label: __('Item (optional)'), fieldtype: 'Link', options: 'Item' },
		{ fieldname: 'warehouse', label: __('Warehouse (optional)'), fieldtype: 'Link', options: 'Warehouse' },
		{ fieldname: 'batch', label: __('Batch (optional)'), fieldtype: 'Link', options: 'Batch' },
	]) {
		const column = $('<div class="col-sm-4">').appendTo(content.find('.lot-cleanup-filters'));
		fields[df.fieldname] = frappe.ui.form.make_control({ parent: column,
			df: { ...df, change: () => { if (ready && clearBulk()) load(0, true); } }, render_input: true });
	}
	content.find('.lot-cleanup-prev').on('click', () => { if (!busy && index > 0) { index--; render(history[index]); } });
	content.find('.lot-cleanup-next').on('click', () => {
		if (busy) return;
		if (index < history.length - 1) { index++; render(history[index]); }
		else if (history[index]?.has_more) load(history[index].next_start);
	});
	content.find('.lot-cleanup-confirm').on('change', function () {
		syncAction();
	});
	content.find('.lc-select-all-eligible').on('change', async function () {
		if (!this.checked) { if (clearBulk() && history[index]) render(history[index]); return; }
		const epoch = ++bulkEpoch; clearTimeout(bulkTimer); invalidate();
		updateBulk({ phase: 'queued', checked_groups: 0, total_groups: 0, eligible: 0, review: 0 });
		try {
			const response = await frappe.call({ method: `${api}.start_bulk_preview`, type: 'POST', args: {
				item: fields.item.get_value(), warehouse: fields.warehouse.get_value(), batch: fields.batch.get_value(),
			} });
			if (epoch !== bulkEpoch) return;
			updateBulk(response.message); pollBulk(epoch);
		} catch (error) {
			if (epoch === bulkEpoch) {
				updateBulk({ phase: 'failed', error: __('Unable to start scan. Check background workers and try again.'), eligible: 0, review: 0, checked_groups: 0, total_groups: 0 });
			}
		}
	});
	content.find('.lc-bulk-retry').on('click', () => pollBulk(bulkEpoch));
	content.find('.lot-cleanup-submit').on('click', async () => {
		if (busy || !selectedCount() || !content.find('.lot-cleanup-confirm').prop('checked')) return;
		if (bulkState) {
			busy = true; const jobId = bulkState.job_id; invalidate();
			try {
				const response = await frappe.call({ method: `${api}.start_bulk_apply`, type: 'POST', args: { job_id: jobId, approved: true } });
				updateBulk(response.message); pollBulk(bulkEpoch);
			} finally { busy = false; syncAction(); }
			return;
		}
		++generation; busy = true; const expected = { ...approvals }; invalidate(); navigation();
		try {
			await frappe.call({ method: `${api}.apply_cleanup`, type: 'POST',
				args: { lot_names: Object.keys(expected), expected }, freeze: true,
				freeze_message: __('Applying approved lot corrections…') });
			frappe.show_alert({ message: __('Approved lot corrections applied.'), indicator: 'green' });
		} finally { busy = false; await load(0, true); }
	});
	page.set_primary_action(__('Refresh'), () => { if (clearBulk()) load(0, true); });
	ready = true;
	wrapper.load_cleanup_candidates = () => { if (clearBulk()) load(0, true); };
};

frappe.pages['dispensing-lot-cleanup'].on_page_show = function (wrapper) {
	wrapper.load_cleanup_candidates?.();
};
