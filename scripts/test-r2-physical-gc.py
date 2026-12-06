#!/usr/bin/env python3
import copy
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import Mock

spec = importlib.util.spec_from_file_location('gc', Path(__file__).with_name('r2-physical-gc.py'))
gc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gc)
K = 'debs/' + 'a' * 64 + '.deb'
ROW = {'sha256': 'a' * 64, 'size': 3, 'refs': 2, 'ownership': 'managed'}


def snapshot(refs=2, external=False):
    row = dict(ROW, refs=refs, ownership='external' if external else 'managed')
    return {'objects': {K: row} if refs else {}, 'garbage': {K: 0}}


def state():
    return gc.observe(None, snapshot(), '1' * 64, 0)


def mature():
    first = gc.observe(state(), snapshot(0), '2' * 64, 1)
    return gc.observe(first, snapshot(0), '3' * 64, 1 + gc.GRACE)


class FutureOnly(unittest.TestCase):
    def test_empty_baseline_does_not_adopt_garbage(self):
        self.assertEqual(gc.observe(None, snapshot(0), '1' * 64, 0)['pending'], {})

    def test_shared_reference_retains_object(self):
        self.assertEqual(gc.observe(state(), snapshot(1), '2' * 64, 1)['pending'], {})

    def test_last_reference_requires_delay(self):
        first = gc.observe(state(), snapshot(0), '2' * 64, 1)
        self.assertEqual(gc.candidates(first, 2 * gc.GRACE), {})
        second = gc.observe(first, snapshot(0), '3' * 64, 2)
        self.assertEqual(gc.candidates(second, gc.GRACE), {})
        self.assertEqual(list(gc.candidates(second, gc.GRACE + 1)), [K])

    def test_same_receipt_not_confirmation(self):
        first = gc.observe(state(), snapshot(0), '2' * 64, 1)
        self.assertEqual(gc.observe(first, snapshot(0), '2' * 64, gc.GRACE)['pending'][K]['confirmations'], 1)

    def test_receipt_content_reuse_rejected(self):
        with self.assertRaises(ValueError):
            gc.observe(state(), snapshot(0), '1' * 64, 1)

    def test_external_never_candidate(self):
        first = gc.observe(None, snapshot(external=True), '1' * 64, 0)
        self.assertEqual(gc.observe(first, snapshot(0), '2' * 64, 1)['pending'], {})

    def test_restore_cancels_event(self):
        restored = gc.observe(mature(), snapshot(1), '4' * 64, 2 * gc.GRACE)
        self.assertEqual(gc.candidates(restored, 3 * gc.GRACE), {})

    def test_remove_after_restore_starts_fresh_delay(self):
        restored = gc.observe(mature(), snapshot(1), '4' * 64, 2 * gc.GRACE)
        deleted = gc.observe(restored, snapshot(0), '5' * 64, 2 * gc.GRACE + 1)
        self.assertEqual(deleted['pending'][K]['removed_at'], 2 * gc.GRACE + 1)

    def test_baseline_does_not_mutate_source(self):
        original = snapshot()
        s = gc.observe(None, original, '1' * 64, 0)
        s['objects'][K]['size'] = 7
        self.assertEqual(original['objects'][K]['size'], 3)

    def test_backward_clock_rejected(self):
        with self.assertRaises(ValueError):
            gc.observe(mature(), snapshot(0), '4' * 64, 0)

    def test_bad_key_rejected(self):
        with self.assertRaises(ValueError):
            gc.observe(None, {'objects': {'debs/../Packages': ROW}}, '1' * 64, 0)

    def test_production_sealed_even_empty_plan(self):
        client = Mock()
        with self.assertRaises(ValueError):
            gc.delete_isolated(client, 'b', 'repo/', gc.OWNER, mature(), gc.GRACE + 1, lambda: '3' * 64)
        client.delete_object.assert_not_called()

    def test_foreign_owner_protected(self):
        client = Mock()
        client.head_object.return_value = {'ContentLength': 3, 'ETag': 'old', 'Metadata': {}}
        result = gc.delete_isolated(client, 'b', 'catalog-e2e/r2-gc-unit/', gc.TEST_OWNER,
                                    mature(), gc.GRACE + 1, lambda: '3' * 64)
        self.assertEqual(len(result['protected']), 1)
        client.delete_object.assert_not_called()

    def test_new_head_refuses_before_s3(self):
        client = Mock()
        with self.assertRaises(ValueError):
            gc.delete_isolated(client, 'b', 'catalog-e2e/r2-gc-unit/', gc.TEST_OWNER,
                               mature(), gc.GRACE + 1, lambda: '4' * 64)
        client.head_object.assert_not_called()

    def test_race_after_head_refuses_delete(self):
        client = Mock()
        client.head_object.return_value = {'ContentLength': 3, 'ETag': 'old', 'Metadata': {
            'owner': gc.TEST_OWNER, 'owner-version': '1', 'sha256': 'a' * 64, 'size': '3'}}
        gate = Mock(side_effect=['3' * 64, '4' * 64])
        with self.assertRaises(ValueError):
            gc.delete_isolated(client, 'b', 'catalog-e2e/r2-gc-unit/', gc.TEST_OWNER,
                               mature(), gc.GRACE + 1, gate)
        client.delete_object.assert_not_called()



class CoordinatedDeletion(unittest.TestCase):
    def client(self,owner=None):
        s=Mock()
        s.head_object.side_effect=[{'ContentLength':3,'ETag':'tag','Metadata':{
            'owner':owner or gc.OWNER,'owner-version':'1','sha256':'a'*64,'size':'3'}},self.error(404)]
        return s

    @staticmethod
    def error(code):
        from botocore.exceptions import ClientError
        return ClientError({'ResponseMetadata':{'HTTPStatusCode':code}},'HeadObject')

    def delete(self,s,gate=None):
        return gc.delete_coordinated(s,'b',gc.OWNER,mature(),gc.GRACE+1,gate or (lambda:'3'*64))

    def test_owned_delete_requires_authenticated_post_head_404(self):
        s=self.client();result=self.delete(s)
        self.assertEqual(result['deleted'],[K]);s.delete_object.assert_called_once_with(Bucket='b',Key=K)

    def test_foreign_candidate_is_protected(self):
        s=self.client('foreign');result=self.delete(s)
        self.assertEqual(result['protected'],[K]);s.delete_object.assert_not_called()

    def test_403_412_500_are_not_absence(self):
        for code in [403,412,500]:
            with self.subTest(code=code):
                s=self.client();s.head_object.side_effect=self.error(code)
                with self.assertRaises(type(self.error(code))):self.delete(s)
                s.delete_object.assert_not_called()

    def test_stale_or_lost_lock_before_head_and_after_head(self):
        for index in [0,1]:
            s=self.client();gate=Mock(side_effect=(['4'*64] if index==0 else ['3'*64,'4'*64]))
            with self.assertRaises(ValueError):self.delete(s,gate)
            s.delete_object.assert_not_called()
            self.assertEqual(s.head_object.call_count,index)

    def test_post_delete_200_or_403_is_failure(self):
        for bad in [{'ContentLength':3},self.error(403)]:
            s=self.client();head=s.head_object.side_effect
            s.head_object.side_effect=[next(head),bad]
            with self.assertRaises((ValueError,type(self.error(403)))):self.delete(s)
            s.delete_object.assert_called_once()

    def test_presence_journal_does_not_confirm_other_missing_candidates(self):
        first=gc.observe(state(),snapshot(0),'2'*64,1)
        # An unrelated valid present publication does not advance the missing
        # round or its clock, nor turn legacy garbage into a tracked candidate.
        other='debs/'+'b'*64+'.deb'
        row=dict(ROW,sha256='b'*64)
        noted=gc.note_present(first,{'objects':{other:row}},'4'*64,100)
        self.assertEqual(noted['pending'][K],first['pending'][K])
        self.assertEqual(noted['last_receipt'],'2'*64)
        self.assertEqual(noted['present_receipts'][other],'4'*64)
        self.assertNotIn(K,noted['objects'])
        self.assertEqual(gc.candidates(noted,10*gc.GRACE),{})

    def test_external_present_transition_revokes_managed_pending(self):
        noted=gc.note_present(mature(),snapshot(1,external=True),'4'*64,2*gc.GRACE)
        self.assertEqual(noted['pending'],{})
        missing=gc.observe(noted,snapshot(0),'5'*64,3*gc.GRACE)
        self.assertEqual(missing['pending'],{})


if __name__ == '__main__':
    unittest.main()
