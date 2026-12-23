"""Pure regression tests: mocked persistence, no stock or accounting fixtures."""
import copy
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe
from beveren_health.scripts import dispensing_lot_cleanup as cleanup
from beveren_health.beveren_health.doctype.dispensing_lot.dispensing_lot import DispensingLot

REAL_SCOPE_SNAPSHOT = cleanup._scope_snapshot


class MemoryLot(DispensingLot):
    def __init__(self, qty=30, status='Partially Sold', transactions=None, **kwargs):
        self.__dict__.update(name='TEST-LOT', item='TEST-ITEM', warehouse='TEST-WH',
                             batch_no='TEST-BATCH', stock_uom='PACK', uom='UNIT',
                             initial_qty=30, remaining_qty=qty, status=status,
                             serial_no='TEST-SERIAL', modified='2026-12-23',
                             transactions=[frappe._dict(r) for r in (transactions or [])])
        self.__dict__.update(kwargs)

    def as_dict(self, *args, **kwargs):
        return copy.deepcopy(self.__dict__)

    def __deepcopy__(self, memo):
        # Keep this fixture independent of the mocked frappe.get_doc factory.
        clone = MemoryLot()
        clone.__dict__.update(copy.deepcopy(self.__dict__, memo))
        return clone

    def validate_batch_item(self):
        pass


def transaction(direction, qty, uom='UNIT', reference='Sales Invoice', remarks=''):
    return dict(transaction_type=direction, qty=qty, uom=uom,
                reference_doctype=reference, reference_name='TEST-DOC', remarks=remarks)


class CleanupTest(unittest.TestCase):
    def setUp(self):
        self.db = Mock()
        self.lot = MemoryLot(transactions=[transaction('Out', 1, 'PACK')])
        self.stock = 0.0
        self.extra_lots = []
        self.patches = [patch.object(cleanup.frappe, 'db', self.db),
                        patch.object(cleanup.frappe, 'get_system_settings', return_value="Banker's Rounding"),
                        patch.object(cleanup.frappe, 'throw', side_effect=ValueError('Invalid lot history')),
                        patch('beveren_health.beveren_health.doctype.dispensing_lot.dispensing_lot._', side_effect=lambda text: text),
                        patch.object(cleanup.frappe, 'local', SimpleNamespace(site='serene.localhost')),
                        patch.object(cleanup.frappe, 'session', SimpleNamespace(user='Administrator')),
                        patch.object(cleanup.frappe, 'get_doc', side_effect=lambda *a, **k: copy.deepcopy(self.lot)),
                        patch.object(cleanup.frappe, 'get_all', return_value=['TEST-LOT']),
                        patch.object(cleanup, '_scope_snapshot', side_effect=self.snapshot)]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def snapshot(self, *scope):
        peers = [lot for lot in [self.lot] + self.extra_lots if lot.status in cleanup.OPEN]
        return dict(stock_uom='PACK',batch_stock=self.stock,factors={'PACK':1,'UNIT':1/30},
                    peers=[{key:lot.get(key) for key in ('name','remaining_qty','status','uom','modified')} for lot in peers])

    def approved(self):
        row = cleanup.run(names=['TEST-LOT'])['rows'][0]
        return {'TEST-LOT': row['fingerprint']}

    def test_default_preview_never_writes(self):
        result = cleanup.run()
        self.assertEqual(result['counts'], {'eligible': 1})
        self.assertEqual(result['rows'][0]['after']['remaining_qty'], 0)
        self.assertEqual(self.lot.remaining_qty, 30)
        self.db.set_value.assert_not_called()
        self.db.commit.assert_not_called()

    def test_apply_only_approved_derived_fields(self):
        before = self.lot.as_dict()
        result = cleanup.run(apply=True, names=['TEST-LOT'], expected=self.approved())
        self.assertEqual(result['counts'], {'updated': 1})
        self.db.set_value.assert_called_once_with('Dispensing Lot', 'TEST-LOT',
            {'remaining_qty': 0, 'status': 'Delivered', 'serial_no': None})
        self.assertEqual(self.lot.as_dict(), before)
        self.db.commit.assert_not_called()

    def test_apply_requires_names_and_preview(self):
        for kwargs in ({}, {'names':['TEST-LOT']}, {'names':['TEST-LOT'],'expected':{}}):
            with self.assertRaises(ValueError): cleanup.run(apply=True, **kwargs)
        self.db.set_value.assert_not_called()

    def test_stale_preview_is_rejected(self):
        expected=self.approved()
        self.lot.transactions.append(frappe._dict(transaction('In', 5)))
        with self.assertRaisesRegex(ValueError, 'stale'):
            cleanup.run(apply=True,names=['TEST-LOT'],expected=expected)
        self.db.set_value.assert_not_called()
        self.db.rollback.assert_called_once_with(save_point='dispensing_lot_cleanup')

    def test_reopening_closed_lot_requires_review(self):
        self.lot=MemoryLot(qty=0,status='Delivered')
        self.assertEqual(cleanup._plan(self.lot)['action'],'review')

    def test_quantity_increase_requires_review(self):
        self.lot=MemoryLot(qty=10,status='Active')
        self.assertEqual(cleanup._plan(self.lot)['action'],'review')

    def test_pack_sale_after_reconciliation_history(self):
        self.lot.transactions=[frappe._dict(t) for t in [
            transaction('Out',30,reference='Stock Reconciliation'),
            transaction('In',30,reference='Stock Reconciliation'),transaction('Out',1,'PACK')]]
        self.assertEqual(cleanup._plan(self.lot)['after']['remaining_qty'],0)

    def test_returns_and_cancellation_remain_intact(self):
        for history,expected in [([transaction('Out',1,'PACK'),transaction('In',5)],5),
                                 ([transaction('Out',1,'PACK'),transaction('In',1,'PACK')],30)]:
            lot=MemoryLot(transactions=history)
            self.assertEqual(cleanup._plan(lot)['after']['remaining_qty'],expected)

    def test_fractional_balances_preserved_and_dust_closed(self):
        for qty in (0.25,0.5,0.049):
            lot=MemoryLot(qty=qty,transactions=[transaction('Out',30-qty)])
            self.assertEqual(cleanup._plan(lot)['after']['remaining_qty'],0 if qty<0.05 else qty)

    def test_reconciliation_closes_inactive(self):
        lot=MemoryLot(transactions=[transaction('Out',30,reference='Stock Reconciliation')])
        self.assertEqual(cleanup._plan(lot)['after']['status'],'Inactive')

    def test_idempotent_after_application(self):
        expected=self.approved()
        def persist(doctype,name,values): self.lot.__dict__.update(values)
        self.db.set_value.side_effect=persist
        cleanup.run(apply=True,names=['TEST-LOT'],expected=expected)
        self.assertEqual(cleanup.run()['counts'],{'unchanged':1})
        self.assertEqual(self.db.set_value.call_count,1)

    def test_atomic_rollback_if_later_lot_is_stale(self):
        second=copy.deepcopy(self.lot);second.name='ZZ-LOT'
        expected={'TEST-LOT':cleanup._plan(self.lot)['fingerprint'],'ZZ-LOT':'stale'}
        with patch.object(cleanup.frappe,'get_doc',side_effect=[self.lot,second]):
            with self.assertRaises(ValueError):
                cleanup.run(apply=True,names=list(expected),expected=expected)
        self.db.rollback.assert_called_once_with(save_point='dispensing_lot_cleanup')

    def test_missing_scope_and_negative_history_require_review(self):
        for lot in (MemoryLot(batch_no=None), MemoryLot(transactions=[transaction('Out',40)])):
            self.assertEqual(cleanup._plan(lot)['action'],'review')

    def test_nonlocal_sites_and_nonadmin_blocked(self):
        with patch.object(cleanup.frappe,'local',SimpleNamespace(site='serene-prod.m.frappe.cloud')):
            with self.assertRaises(PermissionError): cleanup.run()
        with patch.object(cleanup.frappe,'session',SimpleNamespace(user='cashier')):
            with self.assertRaises(PermissionError): cleanup.run()

    def test_failed_write_rolls_back_without_commit(self):
        self.db.set_value.side_effect=RuntimeError('write failed')
        with self.assertRaises(RuntimeError):
            cleanup.run(apply=True,names=['TEST-LOT'],expected=self.approved())
        self.db.rollback.assert_called_once_with(save_point='dispensing_lot_cleanup')
        self.db.commit.assert_not_called()

    def test_unapproved_reopening_cannot_apply(self):
        self.lot=MemoryLot(qty=0,status='Delivered')
        with self.assertRaisesRegex(ValueError,'not eligible'):
            cleanup.run(apply=True,names=['TEST-LOT'],expected=self.approved())
        self.db.set_value.assert_not_called()

    def test_negative_stored_balance_requires_review(self):
        self.lot=MemoryLot(qty=-1,transactions=[transaction('Out',1,'PACK')])
        self.assertEqual(cleanup._plan(self.lot)['action'],'review')

    def test_invalid_names_and_apply_types_are_rejected(self):
        for names in ([],['TEST-LOT','TEST-LOT'],[None]):
            with self.assertRaises(ValueError):cleanup.run(names=names)
        with self.assertRaises(ValueError):cleanup.run(apply='false')

    def test_cached_preview_context_is_never_used_to_apply(self):
        with self.assertRaisesRegex(ValueError,'fresh database reads'):
            cleanup._execute(apply=True,names=['TEST-LOT'],expected=self.approved(),preview_context={})
        self.db.set_value.assert_not_called()

    def test_batch_mismatch_is_review_and_apply_blocked(self):
        self.stock=1
        row=cleanup.run(names=['TEST-LOT'])['rows'][0]
        self.assertEqual(row['action'],'review')
        self.assertFalse(row['batch_check']['matches'])
        with self.assertRaisesRegex(ValueError,'not eligible'):
            cleanup.run(apply=True,names=['TEST-LOT'],expected={'TEST-LOT':row['fingerprint']})
        self.db.set_value.assert_not_called()

    def test_matching_nonzero_batch_preserves_other_lot(self):
        self.extra_lots=[MemoryLot(name='PEER',qty=15,status='Active')]
        self.stock=0.5
        row=cleanup.run()['rows'][0]
        self.assertEqual(row['action'],'eligible')
        self.assertAlmostEqual(row['batch_check']['projected_open_lot_stock_qty'],0.5)
        self.assertEqual(self.extra_lots[0].remaining_qty,15)

    def test_zero_stock_does_not_force_history_balance_to_zero(self):
        self.lot=MemoryLot(qty=30,transactions=[transaction('Out',5)])
        row=cleanup.run()['rows'][0]
        self.assertEqual(row['action'],'review')
        self.assertEqual(row['after']['remaining_qty'],25)

    def test_stock_and_peer_changes_invalidate_preview(self):
        for change in ('stock','peer'):
            self.stock=0
            self.extra_lots=[]
            expected=self.approved()
            if change=='stock':self.stock=1
            else:self.extra_lots=[MemoryLot(name='PEER',qty=30)]
            with self.assertRaisesRegex(ValueError,'stale'):
                cleanup.run(apply=True,names=['TEST-LOT'],expected=expected)
        self.db.set_value.assert_not_called()

    def test_uom_conversion_changes_invalidate_preview(self):
        expected=self.approved()
        snapshot=self.snapshot()
        snapshot['factors']['UNIT']=1/60
        with patch.object(cleanup,'_scope_snapshot',return_value=snapshot):
            with self.assertRaisesRegex(ValueError,'stale'):
                cleanup.run(apply=True,names=['TEST-LOT'],expected=expected)

    def test_missing_conversion_and_stock_errors_are_review(self):
        snapshot=self.snapshot();snapshot['factors'].pop('UNIT')
        with patch.object(cleanup,'_scope_snapshot',return_value=snapshot):
            self.assertEqual(cleanup.run()['counts'],{'review':1})
        with patch.object(cleanup,'_scope_snapshot',side_effect=RuntimeError('stock unavailable')):
            self.assertEqual(cleanup.run()['counts'],{'review':1})

    def test_negative_batch_stock_is_review(self):
        self.stock=-1
        self.assertEqual(cleanup.run()['counts'],{'review':1})

    def test_multiple_selected_lots_are_checked_together(self):
        other=MemoryLot(name='SECOND',transactions=[transaction('Out',1,'PACK')])
        self.extra_lots=[other]
        with patch.object(cleanup.frappe,'get_doc',side_effect=lambda dt,name,**kw:copy.deepcopy(self.lot if name=='TEST-LOT' else other)):
            preview=cleanup.run(names=['TEST-LOT','SECOND'])
            self.assertEqual(preview['counts'],{'eligible':2})
            self.assertTrue(all(r['batch_check']['matches'] for r in preview['rows']))
            expected={r['name']:r['fingerprint'] for r in preview['rows']}
            result=cleanup.run(apply=True,names=['TEST-LOT','SECOND'],expected=expected)
            self.assertEqual(result['counts'],{'updated':2})
        self.assertEqual({call.args[0] for call in self.db.set_value.call_args_list},{'Dispensing Lot'})

    def test_omitting_other_needed_correction_blocks_scope(self):
        self.extra_lots=[MemoryLot(name='SECOND',transactions=[transaction('Out',1,'PACK')])]
        self.assertEqual(cleanup.run()['counts'],{'review':1})

    def test_scope_loader_filters_item_warehouse_batch_and_keeps_fraction(self):
        self.db.get_value.side_effect=['PACK','TEST-ITEM']
        def get_rows(doctype,**kwargs):
            if doctype=='UOM Conversion Detail':
                return [frappe._dict(uom='UNIT',conversion_factor=1/30)]
            self.assertEqual(kwargs['filters']['item'],'TEST-ITEM')
            self.assertEqual(kwargs['filters']['warehouse'],'TEST-WH')
            self.assertEqual(kwargs['filters']['batch_no'],'TEST-BATCH')
            return [frappe._dict(name='PEER',remaining_qty=0.25,status='Partially Sold',uom='UNIT',modified='today')]
        with patch.object(cleanup.frappe,'get_all',side_effect=get_rows),patch.object(cleanup,'_batch_stock',return_value=0.25/30):
            snapshot=REAL_SCOPE_SNAPSHOT('TEST-ITEM','TEST-WH','TEST-BATCH')
        self.assertEqual(snapshot['peers'][0]['remaining_qty'],0.25)

    def test_physical_stock_api_includes_expired_and_ignores_reservations(self):
        with patch('erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle.get_batch_qty_for_stock',return_value=2.5) as api:
            self.assertEqual(cleanup._batch_stock('I','W','B'),2.5)
            api.assert_called_once_with(item_code='I',warehouse='W',batch_no='B',
                for_stock_levels=True,ignore_reserved_stock=True,consider_negative_batches=True,
                do_not_check_future_batches=True)


if __name__=='__main__':
    unittest.main()
