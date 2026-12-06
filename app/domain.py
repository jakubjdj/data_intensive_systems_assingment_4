"""CSV parsing, balanced deterministic placement and edit validation."""
import csv
import hashlib
import math
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

NUMBERS = {'Customer_Age', 'Quantity', 'Unit_Price', 'Discount_Percentage',
           'Sales_Amount', 'Cost_Amount', 'Profit', 'Delivery_Days',
           'Customer_Rating', 'Inventory_Level', 'Order_Year'}
INTEGERS = {'Quantity', 'Order_Year'}
DERIVED = {'Sales_Amount', 'Profit', 'Order_Year'}
IMMUTABLE = {'Transaction_ID'} | DERIVED


class Conflict(Exception):
    pass


def load_csv(path):
    with open(path, encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        fields = reader.fieldnames
        rows = []
        for raw in reader:
            row = {}
            for key, value in raw.items():
                value = value.strip() if value is not None else ''
                if key in NUMBERS and value:
                    try:
                        number = float(value)
                        row[key] = (int(number) if key in INTEGERS and number.is_integer()
                                    else number) if math.isfinite(number) else None
                    except ValueError:
                        row[key] = None
                else:
                    row[key] = value or None
            rows.append(row)
    return fields, rows


def partition(rows):
    # Keep duplicate CSV IDs as one logical transaction; first occurrence wins.
    unique = {}
    for row in rows:
        if not row.get('Transaction_ID'):
            raise ValueError('CSV contains a transaction without an ID')
        unique.setdefault(row['Transaction_ID'], row)
    ordered = sorted(unique, key=lambda key: hashlib.sha256(key.encode()).hexdigest())
    return [(unique[key], ('sql', 'mongo', 'both')[index % 3])
            for index, key in enumerate(ordered)]


def apply_changes(data, changes):
    if not changes:
        raise ValueError('Change at least one field')
    updated = dict(data)
    for key, value in changes.items():
        if key not in data or key in IMMUTABLE:
            raise ValueError(f'{key} cannot be edited')
        if key in NUMBERS:
            if value is None or value == '':
                raise ValueError(f'{key} must be a number')
            if isinstance(value, bool):
                raise ValueError(f'{key} must be a number')
            try:
                number = float(value)
            except (TypeError, ValueError):
                raise ValueError(f'{key} must be a number')
            if not math.isfinite(number) or number < 0:
                raise ValueError(f'{key} must be finite and nonnegative')
            if key in INTEGERS and not number.is_integer():
                raise ValueError(f'{key} must be a whole number')
            if key == 'Quantity' and number < 1:
                raise ValueError('Quantity must be at least 1')
            if key == 'Discount_Percentage' and number > 100:
                raise ValueError('Discount must be between 0 and 100')
            if key == 'Customer_Rating' and not 1 <= number <= 5:
                raise ValueError('Rating must be between 1 and 5')
            updated[key] = int(number) if key in INTEGERS else number
        else:
            if value is not None and not isinstance(value, str):
                raise ValueError(f'{key} must be text')
            value = value.strip() if value else None
            if value and len(value) > 500:
                raise ValueError(f'{key} is too long')
            updated[key] = value
    if 'Order_Date' in changes:
        updated['Order_Year'] = date.fromisoformat(updated['Order_Date']).year
    if 'Return_Flag' in changes and updated['Return_Flag'] not in ('Yes', 'No'):
        raise ValueError('Return_Flag must be Yes or No')
    if {'Quantity', 'Unit_Price', 'Discount_Percentage'} & changes.keys():
        q, price, discount = (Decimal(str(updated[k])) for k in
                              ('Quantity', 'Unit_Price', 'Discount_Percentage'))
        updated['Sales_Amount'] = float((q * price * (1 - discount / 100)).quantize(
            Decimal('.01'), rounding=ROUND_HALF_UP))
    if {'Quantity', 'Unit_Price', 'Discount_Percentage', 'Cost_Amount'} & changes.keys():
        updated['Profit'] = float((Decimal(str(updated['Sales_Amount'])) -
                                   Decimal(str(updated['Cost_Amount']))).quantize(
                                       Decimal('.01'), rounding=ROUND_HALF_UP))
    differences = {k: {'before': data.get(k), 'after': v}
                   for k, v in updated.items() if data.get(k) != v}
    if not differences:
        raise ValueError('No values changed')
    return updated, differences
