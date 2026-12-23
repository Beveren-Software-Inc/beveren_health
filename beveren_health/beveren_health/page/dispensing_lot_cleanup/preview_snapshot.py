"""Bulk-read the same physical-stock and lot inputs used by live validation.

For previews only. Apply always reloads live documents, UOMs and batch stock.
"""
from collections import defaultdict
import frappe


def build(filters):
    from erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle import get_batch_qty_for_stock

    parents = frappe.get_all('Dispensing Lot',filters=filters,fields=['*'],limit_page_length=0)
    documents = {row.name:dict(row,doctype='Dispensing Lot',transactions=[]) for row in parents}
    names = sorted(documents)
    for start in range(0,len(names),2000):
        children = frappe.get_all('Dispensing Lot Transaction',
            filters={'parent':['in',names[start:start+2000]],'parenttype':'Dispensing Lot'},
            fields=['*'],order_by='parent asc, idx asc',limit_page_length=0)
        for child in children:
            documents[child.parent]['transactions'].append(dict(child))
    batch_items = dict(frappe.get_all('Batch',fields=['name','item'],as_list=True,limit_page_length=0))
    stock_uoms = dict(frappe.get_all('Item',fields=['name','stock_uom'],as_list=True,limit_page_length=0))
    factors = defaultdict(dict)
    for row in frappe.get_all('UOM Conversion Detail',filters={'parenttype':'Item'},
            fields=['parent','uom','conversion_factor'],limit_page_length=0):
        factors[row.parent][row.uom] = float(row.conversion_factor or 0)
    for item,uom in stock_uoms.items():
        factors[item][uom] = 1.0
    stock = defaultdict(float)
    balances = get_batch_qty_for_stock(for_stock_levels=True,ignore_reserved_stock=True,
        consider_negative_batches=True,do_not_check_future_batches=True)
    for balance in balances:
        stock[(batch_items.get(balance.batch_no),balance.warehouse,balance.batch_no)] += float(balance.qty or 0)
    scope_names, peers = defaultdict(list), defaultdict(list)
    for row in parents:
        scope=(row.item,row.warehouse,row.batch_no)
        scope_names[scope].append(row.name)
        if row.status in ('Active','Partially Sold'):
            peers[scope].append({field:row.get(field) for field in ('name','remaining_qty','status','uom','modified')})
    snapshots={}
    for scope in scope_names:
        item,warehouse,batch=scope
        if not stock_uoms.get(item) or batch_items.get(batch)!=item:
            snapshots[scope]=dict(error='Missing stock UOM or batch/item mismatch')
        else:
            snapshots[scope]=dict(stock_uom=stock_uoms[item],batch_stock=stock[scope],
                factors=factors[item],peers=sorted(peers[scope],key=lambda r:r['name']))
    return dict(documents=documents,batch_items=batch_items,snapshots=snapshots,
                scope_names={scope:sorted(scope_names[scope]) for scope in
                    sorted(scope_names,key=lambda scope:tuple(str(part or '') for part in scope))})
