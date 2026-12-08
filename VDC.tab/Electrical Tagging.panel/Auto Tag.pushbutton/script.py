# -*- coding: utf-8 -*-
"""Apply learned rules: tag untagged electrical elements in the active view."""
#pylint: disable=import-error,invalid-name,broad-except
from __future__ import print_function

from pyrevit import script, revit, DB, forms

import vdc_tagger as vt


doc = revit.doc
output = script.get_output()

forms.check_modeldoc(doc=doc, exitscript=True)

view = doc.ActiveView

_ALLOWED_VIEWTYPES = set([
    'FloorPlan', 'CeilingPlan', 'EngineeringPlan', 'AreaPlan',
    'Section', 'Elevation', 'Detail', 'DraftingView',
])
if view.IsTemplate or str(view.ViewType) not in _ALLOWED_VIEWTYPES:
    forms.alert(
        'The active view must be a plan / section / elevation / detail / '
        'drafting view.\n\nSchedules, sheets, 3D views and view templates '
        'cannot host tags.',
        exitscript=True)

rules_path = script.get_document_data_file(file_id='vdc_tagrules',
                                           file_ext='json')
ruleset = vt.RuleSet.load(rules_path)
if not ruleset.rules:
    forms.alert('No rules found. Run "Learn Rules" on a tagged view first.',
                exitscript=True)

output.print_md('Collecting elements...')
elements = vt.collect_taggable(doc, view,
                               extra_categories=ruleset.categories())
if not any(r.get('world') for r in ruleset.rules):
    output.print_md(u'⚠ **Rules file is from an older version** (no exact '
                    u'positions per direction). Run **Learn Rules** again on '
                    u'the reference plan with **Replace all** for accurate '
                    u'tag types and positions.')
already = vt.existing_tagged_ids(doc, view)
symbol_cache = vt.tag_symbol_cache(doc)
output.print_md('Found **{0}** element(s) in view. Matching rules...'
                .format(len(elements)))


def _cat(el):
    return el.Category.Name if el.Category is not None else '(none)'


# per-category tallies: cat -> {seen, candidate, skipped, no rule, ...}
from collections import defaultdict  #pylint: disable=wrong-import-position
tally = defaultdict(lambda: {'seen': 0, 'candidate': 0, 'by_category': 0,
                             'skipped': 0, 'no rule': 0,
                             'tag type missing': 0, 'no location': 0})

jobs = []          # (element, symbol, force_leader, orientation)
skipped = 0
unmatched = []     # (element, signature, reason)

for el in elements:
    cat = _cat(el)
    tally[cat]['seen'] += 1

    if vt.eid_int(el.Id) in already:
        skipped += 1
        tally[cat]['skipped'] += 1
        continue

    sig = vt.element_signature(el)
    if ruleset.should_skip(sig):
        # family was visible but never tagged in the reference plan
        tally[cat]['skipped'] += 1
        continue
    rule, level = ruleset.match_detail(
        sig, allow_category=vt.ALLOW_CATEGORY_FALLBACK)
    if rule is None:
        unmatched.append((el, sig, 'no rule'))
        tally[cat]['no rule'] += 1
        continue

    symbol = vt.resolve_tag_symbol(doc, rule, symbol_cache)
    if symbol is None:
        unmatched.append((el, sig, 'tag type missing'))
        tally[cat]['tag type missing'] += 1
        continue

    if vt.element_point(el) is None:
        unmatched.append((el, sig, 'no location'))
        tally[cat]['no location'] += 1
        continue

    jobs.append({'el': el, 'symbol': symbol,
                 'leader': rule.get('has_leader', False),
                 'orientation': rule.get('orientation', 'Horizontal'),
                 'offset': rule.get('offset', [0.0, 0.0]),
                 'rule': rule})
    tally[cat]['candidate'] += 1
    if level in ('family', 'category'):
        tally[cat]['by_category'] += 1

output.print_md('Placing **{0}** tag(s)...'.format(len(jobs)))
with revit.Transaction('VDC Auto Tag'):
    created, empty_elements, failed_els = vt.place_tags(doc, view, jobs,
                                                        examples=ruleset.examples)
vt.record_created(created)
tagged = len(created)

# ---- report --------------------------------------------------------------
output.print_md('# VDC Electrical Tagger — Auto Tag')
output.print_md('View: **{0}**'.format(view.Name))
output.print_md('- Placed: **{0}** tag(s)'.format(tagged))
output.print_md('- Skipped (already tagged): **{0}**'.format(skipped))
output.print_md('- Removed as blank/"?" (element needs data): **{0}**'
                .format(len(empty_elements)))
output.print_md('- No match / failed: **{0}**'.format(len(unmatched)))
if failed_els:
    output.print_md('- ⚠ Revit API placement errors: **{0}** element(s) — '
                    'check that tag families are loaded and the view supports '
                    'IndependentTags.'.format(len(failed_els)))

# per-category breakdown — reveals e.g. why a whole category went untagged
cat_rows = []
for cat in sorted(tally):
    t = tally[cat]
    cat_rows.append([cat, t['seen'], t['candidate'], t['by_category'],
                     t['skipped'], t['no rule'], t['tag type missing'],
                     t['no location']])
output.print_table(
    table_data=cat_rows,
    title='By category',
    columns=['Category', 'Seen', 'Tagged', 'Fallback (family/category)',
             'Already tagged', 'No rule', 'Tag type missing', 'No location'])

if empty_elements:
    _CAP = 60
    output.print_md('## Elements needing data ({0})'.format(len(empty_elements)))
    output.print_md('_These matched a rule and were tagged, but the tag came '
                    'out blank/"?" because the element is missing the value '
                    'the tag shows. Fill that parameter, then re-run Auto Tag._')
    rows = []
    for el in empty_elements[:_CAP]:
        sig = vt.element_signature(el)
        rows.append([output.linkify(el.Id), sig['category'],
                     sig['family'], sig['type']])
    output.print_table(
        table_data=rows,
        title='Needs data (first {0})'.format(min(_CAP, len(empty_elements))),
        columns=['Element', 'Category', 'Family', 'Type'])
    if len(empty_elements) > _CAP:
        output.print_md('_...and {0} more._'.format(len(empty_elements) - _CAP))

if unmatched:
    _CAP = 40
    output.print_md('## Elements not tagged ({0})'.format(len(unmatched)))
    rows = []
    for el, sig, reason in unmatched[:_CAP]:
        rows.append([
            output.linkify(el.Id),
            sig['category'],
            sig['family'],
            sig['type'],
            reason,
        ])
    output.print_table(
        table_data=rows,
        title='Not tagged (first {0})'.format(min(_CAP, len(unmatched))),
        columns=['Element', 'Category', 'Family', 'Type', 'Reason'])
    if len(unmatched) > _CAP:
        output.print_md('_...and {0} more._'.format(len(unmatched) - _CAP))
    output.print_md('_Tip: categories with a rule are tagged automatically. '
                    'A whole category with no rule (e.g. appliances you do '
                    'not tag) stays untagged by design._')
