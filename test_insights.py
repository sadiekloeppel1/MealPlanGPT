import unittest
from datetime import date, timedelta
from inventory import allocate
from insights import timeline_rows, rescued_from, waste_summary, nutrition_label_html, urgency
from nutrition import check_targets

TODAY = date(2026, 12, 8)


def inv():
    return [{'Ingredient': 'spinach', 'Expiration': TODAY + timedelta(days=1), 'Quantity': 300, 'Unit': 'g'},
            {'Ingredient': 'milk', 'Expiration': TODAY - timedelta(days=1), 'Quantity': 1, 'Unit': 'kg'},
            {'Ingredient': 'onion', 'Expiration': TODAY + timedelta(days=5), 'Quantity': None, 'Unit': 'g'},
            {'Ingredient': 'rice', 'Expiration': None, 'Quantity': 1000, 'Unit': 'g'},
            {'Ingredient': 'eggs', 'Expiration': TODAY, 'Quantity': None, 'Unit': 'g'}]


def ing(name, grams, pantry=''):
    return {'name': name, 'grams': grams, 'measure': '', 'pantry_name': pantry, 'food_query': name}


class TimelineTests(unittest.TestCase):
    def test_rows_sorted_and_labeled(self):
        rows = timeline_rows(inv(), TODAY)
        self.assertEqual([r['Ingredient'] for r in rows], ['milk', 'eggs', 'spinach', 'onion'])  # rice has no date
        self.assertEqual([r['Label'] for r in rows], ['Past date', 'Today', '1 day left', '5 days left'])
        self.assertEqual(rows[0]['Status'], 'Past date')
        self.assertEqual(rows[3]['Status'], 'Coming up (3–7 days)')
        self.assertEqual(rows[1]['Amount'], 'Unknown amount')
        self.assertEqual(rows[2]['Amount'], '300 g')

    def test_urgency_bands(self):
        self.assertEqual([urgency(d)[0] for d in (-3, 0, 2, 3, 7, 8, 90)],
                         ['past', 'soon', 'soon', 'coming', 'coming', 'later', 'later'])


class WasteTests(unittest.TestCase):
    def recipe(self):
        return {'title': 'Spinach omelette', 'servings': 2, 'minutes': 15,
                'ingredients': [ing('spinach', 120, 'spinach'), ing('milk', 50, 'milk'), ing('eggs', 200, 'eggs'),
                                ing('rice', 100, 'rice'), ing('onion', 30, 'onion'), ing('salt', 2)],
                'directions': ['Cook.'], 'reference_ids': [], 'notes': ''}

    def test_counts_only_urgent_valid_stock(self):
        rows = inv(); r = self.recipe()
        _, report = allocate(rows, r, TODAY)
        saved = rescued_from(rows, report, TODAY, r['title'])
        names = [x['Ingredient'] for x in saved]
        self.assertEqual(names, ['spinach', 'eggs'])  # milk is past date, rice/onion not urgent, salt not in pantry
        self.assertEqual(saved[0]['grams'], 120)
        self.assertIsNone(saved[1]['grams'])  # eggs had unknown quantity
        self.assertEqual(waste_summary(saved), {'items': 2, 'grams': 120, 'unmeasured': 1})

    def test_nothing_saved_when_stock_used_up(self):
        rows = [{'Ingredient': 'spinach', 'Expiration': TODAY, 'Quantity': 0, 'Unit': 'g'}]
        r = self.recipe()
        _, report = allocate(rows, r, TODAY)
        self.assertEqual(rescued_from(rows, report, TODAY, r['title']), [])


class LabelTests(unittest.TestCase):
    def result(self, **missing):
        per = {'calories': 512.4, 'protein': 41.2, 'carbs': 30.0, 'fat': 18.6, 'fiber': 4.0, 'sugar': 3.1, 'sodium': 640.0}
        partial = dict(per)
        for k in missing: per[k] = None; partial[k] = missing[k]
        return {'per_serving': per, 'known_subtotal': partial}

    def test_values_and_goal_marks(self):
        res = self.result()
        html = nutrition_label_html(res, check_targets(res, {'calories_max': 800, 'protein_min': 50}), 4)
        self.assertIn('Nutrition Facts', html)
        self.assertIn('512', html)
        self.assertIn('recipe makes 4', html)
        self.assertIn('✓ ≤ 800 · meets goal', html)
        self.assertIn('✗ ≥ 50 · misses goal', html)

    def test_missing_values_never_zero(self):
        res = self.result(sodium=None, fiber=2.5)
        html = nutrition_label_html(res, check_targets(res, {'sodium_max': 800}), 2)
        self.assertIn('<b>Sodium</b> unknown', html)
        self.assertIn('Dietary Fiber ≥2.5g', html)
        self.assertIn('? ≤ 800 · can’t verify', html)
        self.assertIn('never counted as zero', html)


if __name__ == '__main__':
    unittest.main()
