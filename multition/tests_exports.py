"""Exports show what people typed and never run it."""

from decimal import Decimal

from django.test import SimpleTestCase

from internships.services.workflows import build_csv_export
from multition.csv_cells import safe_cell


class SpreadsheetCellTests(SimpleTestCase):
    def test_text_that_starts_like_a_formula_is_shown_as_text(self):
        for text in ('=1+1', '+1', '-1', '@SUM(A1)', '\t=1', '  =1', '\r=1'):
            with self.subTest(text=text):
                self.assertEqual(safe_cell(text), "'" + text)

    def test_ordinary_values_are_unchanged(self):
        self.assertEqual(safe_cell('Ada = Author'), 'Ada = Author')
        self.assertEqual(safe_cell(Decimal('-5.00')), '-5.00')
        self.assertEqual(safe_cell(None), '')

    def test_internship_exports_use_it(self):
        self.assertIn("'=1+1", build_csv_export(['Name'], [['=1+1'], ['Ada']]).decode('utf-8-sig'))
