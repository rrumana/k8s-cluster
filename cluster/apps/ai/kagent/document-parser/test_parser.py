import subprocess
import unittest
from unittest.mock import patch
import server


class ParserFailures(unittest.TestCase):
    def test_password_failure_is_distinct_from_malformed_pdf(self):
        for stderr,code in [(b'Command Line Error: Incorrect password', 'PDF_ENCRYPTED'),
                            (b'Syntax Error: Could not find trailer dictionary', 'INVALID_PDF')]:
            with self.subTest(code=code),patch.object(server.subprocess,'run',return_value=subprocess.CompletedProcess([],1,b'',stderr)):
                status,result=server.extract_pdf(b'%PDF-1.7\nfixture')
                self.assertEqual(status,422)
                self.assertEqual(result['error']['code'],code)

    def test_page_bound_prevents_text_extraction(self):
        with patch.object(server.subprocess,'run',return_value=subprocess.CompletedProcess([],0,b'Pages: 301\n',b'')) as process:
            status,result=server.extract_pdf(b'%PDF-1.7\nfixture')
            self.assertEqual(status,422)
            self.assertEqual(result['error']['code'],'PDF_PAGE_LIMIT')
            self.assertEqual(process.call_count,1)

    def test_process_timeout_is_not_reported_as_an_invalid_source(self):
        with patch.object(server.subprocess,'run',side_effect=subprocess.TimeoutExpired('pdfinfo',10)):
            status,result=server.extract_pdf(b'%PDF-1.7\nfixture')
            self.assertEqual(status,422)
            self.assertEqual(result['error']['code'],'PDF_PROCESS_TIMEOUT')

    def test_image_only_extraction_remains_an_explicit_gap(self):
        def process(args,**kwargs):
            if 'pdfinfo' in args:
                return subprocess.CompletedProcess(args,0,b'Pages: 1\n',b'')
            with open(args[-1],'w') as output:output.write(' \n')
            return subprocess.CompletedProcess(args,0,b'',b'')
        with patch.object(server.subprocess,'run',side_effect=process):
            status,result=server.extract_pdf(b'%PDF-1.7\nfixture')
            self.assertEqual(status,422)
            self.assertEqual(result['error']['code'],'PDF_IMAGE_ONLY')


if __name__=='__main__':unittest.main()
