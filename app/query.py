"""Typed filters and stable ordering, applied to merged records before pagination."""
import json
import math
from datetime import date, datetime, time, timezone

from app.domain import NUMBERS

TEXT_OPERATORS = ('contains', 'not_contains', 'eq', 'neq', 'starts_with', 'ends_with',
                  'is_empty', 'not_empty')
ORDERED_OPERATORS = ('eq', 'neq', 'gt', 'gte', 'lt', 'lte', 'between', 'is_empty', 'not_empty')
METADATA = {'storage_group': ('Storage group', 'text'), 'version': ('Version', 'number'),
            'updated_at': ('Updated at (UTC)', 'datetime'),
            'found_in': ('Found in databases', 'text')}


def query_fields(fields):
    result = []
    for key in fields:
        kind = 'number' if key in NUMBERS else 'date' if key == 'Order_Date' else (
            'time' if key == 'Order_Time' else 'text')
        result.append({'key': key, 'label': key.replace('_', ' '), 'type': kind,
                       'operators': TEXT_OPERATORS if kind == 'text' else ORDERED_OPERATORS})
    result.extend({'key': k, 'label': title, 'type': kind,
                   'operators': TEXT_OPERATORS if kind == 'text' else ORDERED_OPERATORS}
                  for k, (title, kind) in METADATA.items())
    return result


def field_value(record, key):
    if key == 'found_in':
        return ', '.join(sorted(record.get('found_in', [record.get('source', '')])))
    return record.get(key) if key in METADATA else record['data'].get(key)


def comparable(value, kind):
    if value is None or value == '':
        return None
    if kind == 'number':
        if isinstance(value, bool):
            raise ValueError('Expected a number')
        number = float(value)
        if not math.isfinite(number):
            raise ValueError('Expected a finite number')
        return number
    if not isinstance(value, str):
        raise ValueError('Expected text')
    if len(value) > 500:
        raise ValueError('Filter values must be at most 500 characters')
    if kind == 'date':
        return date.fromisoformat(value).toordinal()
    if kind == 'time':
        parsed = time.fromisoformat(value)
        return parsed.hour * 3600 + parsed.minute * 60 + parsed.second + parsed.microsecond / 1e6
    if kind == 'datetime':
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return parsed.replace(tzinfo=timezone.utc).timestamp() if parsed.tzinfo is None else parsed.timestamp()
    return value.casefold()


def parse_filters(raw, fields):
    try:
        filters = json.loads(raw)
    except (ValueError, TypeError):
        raise ValueError('Filters must be a JSON array')
    if not isinstance(filters, list) or len(filters) > 32:
        raise ValueError('Supply at most 32 filter conditions')
    definitions = {f['key']: f for f in query_fields(fields)}
    compiled = []
    for condition in filters:
        if not isinstance(condition, dict):
            raise ValueError('Each filter must be an object')
        field, operator = condition.get('field'), condition.get('operator')
        if not isinstance(field, str) or field not in definitions:
            raise ValueError('Unknown filter attribute')
        definition = definitions[field]
        if operator not in definition['operators']:
            raise ValueError(f'Unsupported operator for {field}')
        value = upper = None
        if operator not in ('is_empty', 'not_empty'):
            try:
                value = comparable(condition.get('value'), definition['type'])
                if value is None or value == '':
                    raise ValueError('Enter a value')
                if operator == 'between':
                    upper = comparable(condition.get('upper'), definition['type'])
                    if upper is None or upper < value:
                        raise ValueError('The upper bound must be at least the lower bound')
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f'{field}: {exc}')
        compiled.append((field, operator, definition['type'], value, upper))
    return compiled


def safe_value(record, field, kind):
    try:
        return comparable(field_value(record, field), kind)
    except (ValueError, TypeError, OverflowError):
        # Dirty source dates/numbers do not break a query or get treated as real values.
        return None


def matches(record, condition):
    field, operator, kind, expected, upper = condition
    actual = safe_value(record, field, kind)
    if operator == 'is_empty':
        return actual is None or actual == ''
    if operator == 'not_empty':
        return actual is not None and actual != ''
    if actual is None:
        return False
    if operator == 'eq':
        return actual == expected
    if operator == 'neq':
        return actual != expected
    if operator == 'contains':
        return expected in actual
    if operator == 'not_contains':
        return expected not in actual
    if operator == 'starts_with':
        return actual.startswith(expected)
    if operator == 'ends_with':
        return actual.endswith(expected)
    if operator == 'gt':
        return actual > expected
    if operator == 'gte':
        return actual >= expected
    if operator == 'lt':
        return actual < expected
    if operator == 'lte':
        return actual <= expected
    return expected <= actual <= upper


def filter_and_sort(records, conditions, sort_by, direction, fields):
    definitions = {f['key']: f for f in query_fields(fields)}
    if sort_by not in definitions:
        raise ValueError('Unknown sort attribute')
    if direction not in ('asc', 'desc'):
        raise ValueError('Sort direction must be asc or desc')
    rows = [r for r in records if all(matches(r, c) for c in conditions)]
    # ID always breaks ties in ascending order, independent of the primary direction.
    rows.sort(key=lambda r: r['id'])
    kind = definitions[sort_by]['type']
    valued, missing = [], []
    for row in rows:
        value = safe_value(row, sort_by, kind)
        if value is None or value == '':
            missing.append(row)
        else:
            valued.append((value, row))
    valued.sort(key=lambda pair: pair[0], reverse=direction == 'desc')
    return [row for _, row in valued] + missing
