import json
import unittest

from app.query import filter_and_sort, parse_filters, query_fields

FIELDS = ['Transaction_ID', 'Customer_Name', 'Profit', 'Order_Date', 'Order_Time', 'Return_Reason']


def record(key, profit, name='Alice', day='2024-01-02', reason=None):
    return {'id': key, 'data': {'Transaction_ID': key, 'Customer_Name': name,
        'Profit': profit, 'Order_Date': day, 'Order_Time': '12:30:00', 'Return_Reason': reason},
        'storage_group': 'both', 'version': 2, 'updated_at': '2024-01-02T10:00:00+00:00',
        'found_in': ['sql', 'mongo']}


class QueryTests(unittest.TestCase):
    def query(self, rows, conditions=(), field='Transaction_ID', direction='asc'):
        compiled = parse_filters(json.dumps(conditions), FIELDS)
        return filter_and_sort(rows, compiled, field, direction, FIELDS)

    def test_numeric_sort_is_global_stable_and_nulls_last_in_both_directions(self):
        rows = [record('C', 100), record('B', 2), record('D', None), record('A', 2)]
        self.assertEqual([r['id'] for r in self.query(rows, field='Profit')], ['A', 'B', 'C', 'D'])
        self.assertEqual([r['id'] for r in self.query(rows, field='Profit', direction='desc')],
                         ['C', 'A', 'B', 'D'])

    def test_combines_case_insensitive_text_and_numeric_range(self):
        rows = [record('A', 25, 'ALICE'), record('B', 200, 'Alice'), record('C', 50, 'Bob')]
        found = self.query(rows, [{'field': 'Customer_Name', 'operator': 'contains', 'value': 'ali'},
            {'field': 'Profit', 'operator': 'between', 'value': 20, 'upper': 100}])
        self.assertEqual([r['id'] for r in found], ['A'])

    def test_text_equality_prefix_suffix_and_exclusions(self):
        rows = [record('A', 1, 'Alice Smith'), record('B', 2, 'Bob Jones')]
        for op, value in [('eq', 'alice smith'), ('starts_with', 'ALI'), ('ends_with', 'SMITH'),
                          ('not_contains', 'jones'), ('neq', 'bob jones')]:
            with self.subTest(op=op):
                result = self.query(rows, [{'field': 'Customer_Name', 'operator': op, 'value': value}])
                self.assertEqual([r['id'] for r in result], ['A'])

    def test_numeric_comparisons(self):
        rows = [record('A', 2), record('B', 10), record('C', 100)]
        for op, expected in [('gt', ['C']), ('gte', ['B', 'C']), ('lt', ['A']),
                             ('lte', ['A', 'B']), ('eq', ['B']), ('neq', ['A', 'C'])]:
            with self.subTest(op=op):
                result = self.query(rows, [{'field': 'Profit', 'operator': op, 'value': '10'}])
                self.assertEqual([r['id'] for r in result], expected)

    def test_date_time_and_utc_timestamp_comparisons(self):
        row = record('A', 10)
        filters = [
            {'field': 'Order_Date', 'operator': 'between', 'value': '2024-01-01', 'upper': '2024-01-02'},
            {'field': 'Order_Time', 'operator': 'gte', 'value': '12:30'},
            {'field': 'updated_at', 'operator': 'eq', 'value': '2024-01-02T12:00:00+02:00'}]
        self.assertEqual(len(self.query([row], filters)), 1)

    def test_empty_values_do_not_match_nonempty_comparisons(self):
        rows = [record('A', None), record('B', 0)]
        self.assertEqual([r['id'] for r in self.query(rows,
            [{'field': 'Profit', 'operator': 'is_empty'}])], ['A'])
        self.assertEqual([r['id'] for r in self.query(rows,
            [{'field': 'Profit', 'operator': 'not_empty'}])], ['B'])
        self.assertEqual([r['id'] for r in self.query(rows,
            [{'field': 'Profit', 'operator': 'neq', 'value': 10}])], ['B'])

    def test_metadata_attributes(self):
        filters = [{'field': 'found_in', 'operator': 'contains', 'value': 'MONGO'},
                   {'field': 'storage_group', 'operator': 'eq', 'value': 'both'},
                   {'field': 'version', 'operator': 'gte', 'value': 2}]
        self.assertEqual(len(self.query([record('A', 10)], filters)), 1)
        self.assertEqual(len(query_fields(FIELDS)), len(FIELDS) + 4)

    def test_rejects_bad_fields_operators_values_and_ranges(self):
        invalid = [
            [{'field': 'DROP TABLE transactions', 'operator': 'eq', 'value': 1}],
            [{'field': 'Profit', 'operator': 'contains', 'value': 1}],
            [{'field': 'Profit', 'operator': 'eq', 'value': 'NaN'}],
            [{'field': 'Profit', 'operator': 'eq', 'value': True}],
            [{'field': 'Profit', 'operator': 'between', 'value': 10, 'upper': 2}],
            [{'field': 'Order_Date', 'operator': 'eq', 'value': 'not a date'}],
            [{'field': 'Customer_Name', 'operator': 'eq', 'value': ''}],
            [{'field': 'Customer_Name', 'operator': 'eq', 'value': 'x' * 501}],
            [None], {}]
        for conditions in invalid:
            with self.subTest(conditions=conditions), self.assertRaises(ValueError):
                parse_filters(json.dumps(conditions), FIELDS)
        with self.assertRaises(ValueError):
            parse_filters('invalid JSON', FIELDS)
        with self.assertRaises(ValueError):
            self.query([], field='unknown')


if __name__ == '__main__':
    unittest.main()
