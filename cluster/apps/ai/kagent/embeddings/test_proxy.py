import os
os.environ.setdefault('AGENT_API_KEY','synthetic-test-only')
import unittest
import proxy

class Bounds(unittest.TestCase):
    def test_valid_embedding(self):
        self.assertEqual(proxy.validate({'model':proxy.MODEL,'input':'short fact'})['dimensions'],768)
    def test_no_routing_or_other_models(self):
        for d in [{'model':'unrelated-model','input':'x'},{'model':proxy.MODEL,'input':'x','base_url':'http://vault'},{'model':proxy.MODEL,'input':'x','dimensions':1024},{'model':proxy.MODEL,'input':[[1,2]]},{'model':proxy.MODEL,'input':['x']*5},{'model':proxy.MODEL,'input':'x'*4097}]:
            with self.subTest(d=d),self.assertRaises(ValueError):proxy.validate(d)
if __name__=='__main__':unittest.main()
