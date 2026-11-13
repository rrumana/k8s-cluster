import unittest
import calculator


class ResearchArithmetic(unittest.TestCase):
    def test_compound_probability_and_expected_volume(self):
        self.assertAlmostEqual(calculator.calculate('1-0.99**365')['value'],0.9744820355477088)
        self.assertAlmostEqual(calculator.calculate('0.01*(1+99)')['value'],1)
        self.assertAlmostEqual(calculator.calculate('log(exp(2))')['value'],2)

    def test_no_execution_attribute_access_or_unbounded_values(self):
        for expression in ['__import__("os")','(1).__class__','[1 for x in range(10)]','2**100000000','exp(10000)','1/0','(-1)**0.5','"text"','True','1+']:
            with self.subTest(expression=expression), self.assertRaises(ValueError):
                calculator.calculate(expression)
