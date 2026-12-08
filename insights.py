"""Kitchen insights: expiration timeline data, food-waste tracking and a
Nutrition Facts style label. Pure functions, no Streamlit, so they are testable."""
from datetime import date
from html import escape
from inventory import pantry_days, grams
from retrieval import normalize

# Fixed status colors; every mark also carries a text label, so color never works alone.
URGENCY = [  # (key, label, color, test on days remaining)
    ('past', 'Past date', '#7a6a62', lambda d: d < 0),
    ('soon', 'Use soon (0–2 days)', '#dc3c3d', lambda d: 0 <= d <= 2),
    ('coming', 'Coming up (3–7 days)', '#f18a59', lambda d: 3 <= d <= 7),
    ('later', 'Later (8+ days)', '#0aac23', lambda d: d >= 8),
]


def urgency(days):
    for key, label, color, test in URGENCY:
        if test(days):
            return key, label, color
    raise ValueError(days)


def days_text(d):
    return 'Past date' if d < 0 else 'Today' if d == 0 else '1 day left' if d == 1 else f'{d} days left'


def timeline_rows(inventory, today):
    """One row per dated pantry batch, soonest first. Unknown dates are left out."""
    rows = []
    for r in inventory:
        if r['Expiration'] is None:
            continue
        d = (r['Expiration'] - today).days
        key, label, color = urgency(d)
        q = r.get('Quantity')
        amount = '' if q is None else f"{q:g} {r.get('Unit', 'g')}"
        rows.append({'Ingredient': r['Ingredient'], 'Expiration': r['Expiration'].isoformat(), 'Days': d,
                     'Status': label, 'Label': days_text(d), 'Amount': amount or 'Unknown amount'})
    rows.sort(key=lambda x: (x['Days'], x['Ingredient'].casefold()))
    return rows


def rescued_from(inventory, report, when, recipe_title, window=2):
    """Soon-to-expire pantry stock a cooked recipe actually used.

    `report` is the allocation report for this recipe against `inventory`
    (before deduction). Only valid stock within `window` days counts. Grams are
    the measured amount allocated; unknown quantities count as used with grams None.
    """
    days = pantry_days(inventory, when)
    urgent = {normalize(n): (n, d) for n, d in days.items() if d is not None and d <= window}
    out = []
    for a in report:
        key = normalize(a['pantry_name'])
        if key not in urgent:
            continue
        name, d = urgent[key]
        measured = a['allocated_g'] > 1e-7
        if not measured and a['unknown_g'] <= 1e-7:
            continue  # nothing of this item was actually available to use
        out.append({'Ingredient': name, 'grams': round(a['allocated_g'], 1) if measured else None,
                    'days_left': d, 'date': when.isoformat(), 'recipe': recipe_title})
    return out


def waste_summary(log):
    items = len(log)
    known = [x['grams'] for x in log if x['grams'] is not None]
    return {'items': items, 'grams': sum(known), 'unmeasured': items - len(known)}


# ---------- Nutrition Facts label ----------
ROWS = [  # (nutrient key, label, unit, bold, indent, target keys)
    ('fat', 'Total Fat', 'g', True, False, ('fat_max',)),
    ('sodium', 'Sodium', 'mg', True, False, ('sodium_max',)),
    ('carbs', 'Total Carbohydrate', 'g', True, False, ('carbs_max',)),
    ('fiber', 'Dietary Fiber', 'g', False, True, ('fiber_min',)),
    ('sugar', 'Total Sugars', 'g', False, True, ()),
    ('protein', 'Protein', 'g', True, False, ('protein_min',)),
]
STATUS_MARK = {'Meets': ('✓', 'meets goal', '#0a7d1c'), 'Misses': ('✗', 'misses goal', '#b3261e'),
               'Unknown': ('?', 'can’t verify', '#7a6a62')}


def _fmt(v, unit):
    if v is None:
        return None
    return f'{v:.0f}{unit}' if unit == 'mg' or v >= 10 else f'{v:.1f}{unit}'


def nutrition_label_html(result, checks, servings):
    """Render per-serving estimates as a Nutrition Facts panel.

    `checks` is nutrition.check_targets output. Missing values show as
    'unknown' (or a partial subtotal), never as zero.
    """
    per = result.get('per_serving', {})
    partial = result.get('known_subtotal', {})
    by_nutrient = {}
    for c in checks:
        by_nutrient[c['Nutrient']] = c

    def value(n, unit):
        v = _fmt(per.get(n), unit)
        if v is not None:
            return v, False
        p = _fmt(partial.get(n), unit)
        return (f'≥{p}' if p else 'unknown'), True

    def goal_badge(n):
        from nutrition import LABELS
        c = by_nutrient.get(LABELS[n])
        if not c:
            return ''
        mark, word, color = STATUS_MARK[c['Status']]
        return (f'<span class="nf-goal" style="color:{color}" title="Goal {escape(c["Rule"])}">'
                f'{mark} {escape(c["Rule"])} · {word}</span>')

    cal, cal_partial = value('calories', '')
    lines = []
    for n, label, unit, bold, indent, _ in ROWS:
        v, _p = value(n, unit)
        cls = 'nf-row' + (' nf-indent' if indent else '')
        name = f'<b>{label}</b>' if bold else label
        lines.append(f'<div class="{cls}"><span>{name} {escape(v)}</span>{goal_badge(n)}</div>')
    note = ('<div class="nf-note">“≥” means some ingredients had no USDA match, so the true value could be higher. '
            'Unknown values are never counted as zero.</div>') if cal_partial or any(
                per.get(n) is None for n, *_ in ROWS) else ''
    return f'''<div class="nf">
<div class="nf-title">Nutrition Facts</div>
<div class="nf-serv">Per serving · recipe makes {int(servings)}</div>
<div class="nf-thick"></div>
<div class="nf-cal"><span>Calories</span><span>{escape(cal)}</span></div>
<div class="nf-calgoal">{goal_badge('calories')}</div>
<div class="nf-med"></div>
{''.join(lines)}
<div class="nf-thick"></div>
<div class="nf-foot">Estimated from USDA FoodData Central (SR Legacy). Not a lab measurement.</div>
{note}
</div>'''


NUTRITION_CSS = '''<style>
.nf{font-family:Helvetica,Arial,sans-serif;color:#111;background:#fff;border:2px solid #111;padding:6px 10px 8px;max-width:360px;margin:6px 0 10px;}
.nf-title{font-weight:900;font-size:2rem;line-height:1;letter-spacing:-0.5px;border-bottom:1px solid #111;padding-bottom:2px;}
.nf-serv{font-size:.9rem;padding:3px 0;}
.nf-thick{border-top:10px solid #111;margin:2px 0;}
.nf-med{border-top:5px solid #111;margin:2px 0 0;}
.nf-cal{display:flex;justify-content:space-between;align-items:baseline;font-weight:900;font-size:1.6rem;line-height:1.1;}
.nf-calgoal{min-height:2px;font-size:.8rem;text-align:right;}
.nf-row{display:flex;justify-content:space-between;gap:8px;border-top:1px solid #111;padding:2px 0;font-size:.92rem;}
.nf-indent{padding-left:16px;}
.nf-goal{font-size:.78rem;font-weight:700;white-space:nowrap;}
.nf-foot{font-size:.72rem;padding-top:3px;}
.nf-note{font-size:.72rem;color:#5a4a42;padding-top:2px;}
</style>'''
