import os
import tempfile
import unittest
from unittest.mock import patch

import documents
import evidence_store
import reports
from test_documents import COMPANY


class DurablePublicEvidence(unittest.TestCase):
    def test_report_survives_service_restart_and_changed_live_source(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, RESEARCH_EVIDENCE_DIRECTORY=directory):
            with patch.object(documents, 'fetch', return_value={'url':'https://example.com/product','body':COMPANY,'content_type':'text/html'}):
                doc = documents.open_document('https://example.com/product')
            passage = documents.read_document(doc['document_id'])
            report = {'title':'Product','scope':'Cached versus uncached performance','status':'complete',
                      'claims':[{'id':'condition','statement':'The rate applies to cached responses.','kind':'author_claim',
                                 'evidence':[{'passage_id':passage['passage_id'],'quote':'The rate applies only to cached responses'}]}],
                      'sections':[{'heading':'Result','claim_ids':['condition']}],
                      'review':[{'claim_id':'condition','verdict':'supported','reason':'Explicit condition in the source.'}]}
            expected = reports.validate_report(report)
            documents._documents.clear()
            documents._passages.clear()
            # A restarted process has no memory records and must not refetch a
            # changed web page in place of the exact version used by this report.
            with patch.object(documents, 'fetch', side_effect=AssertionError('unexpected refetch')):
                restored = reports.validate_report(report)
                self.assertEqual(restored['report_sha256'], expected['report_sha256'])
                self.assertEqual(documents.get(doc['document_id'])['content_sha256'], doc['content_sha256'])

    def test_disk_bound_evicts_old_document_and_its_passages(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, RESEARCH_EVIDENCE_DIRECTORY=directory):
            evidence_store.save_document({'document_id':'old','text':'a'*500})
            evidence_store.save_passage('old-passage','old',0,50)
            with patch.object(evidence_store, 'MAX_BYTES', 700):
                evidence_store.save_document({'document_id':'new','text':'b'*500})
            self.assertIsNone(evidence_store.load_document('old'))
            self.assertIsNone(evidence_store.load_passage('old-passage'))
            self.assertEqual(evidence_store.load_document('new')['text'], 'b'*500)
