# -*- coding: utf-8 -*-
"""Copy tags from a tagged reference view (e.g. A2) to the ACTIVE view
(e.g. A13) of the same apartment type and orientation.

Each element in the active view is matched to the same element in the
reference view (same family/type, same facing, same position after the
automatic shift between the two apartments), and gets EXACTLY the same tag
type, tag position, orientation and leader. Modifies the model: adds tags.
"""
#pylint: disable=import-error,invalid-name,broad-except
from __future__ import print_function

from pyrevit import script, revit, DB, forms

import vdc_tagger as vt


doc = revit.doc
output = script.get_output()
forms.check_modeldoc(doc=doc, exitscript=True)

view = doc.ActiveView
if view.IsTemplate or not isinstance(view, DB.ViewPlan):
    forms.alert('Open the plan you want to tag (e.g. A13) as the active view.',
                exitscript=True)

# ---- pick the reference view (A2) ----------------------------------------
src = forms.select_views(
    title='Pick the TAGGED reference plan (e.g. A2)',
    multiple=False,
    filterfunc=lambda v: isinstance(v, DB.ViewPlan) and not v.IsTemplate
    and v.Id != view.Id)
if not src:
    script.exit()

# ---- match + copy --------------------------------------------------------
rules_path = script.get_document_data_file(file_id='vdc_tagrules',
                                           file_ext='json')
ruleset = vt.RuleSet.load(rules_path)

src_cats = set()
for g in vt.source_tag_groups(doc, src):
    src_cats.add(g['base'].split(u'|')[0])
elements = vt.collect_taggable(doc, view,
                               extra_categories=src_cats | ruleset.categories())
already = vt.existing_tagged_ids(doc, view)

jobs, matched, unmatched, (tx, ty), votes = vt.build_transfer_jobs(
    doc, src, elements, skip_ids=already)

if not matched:
    forms.alert('Could not match any element between "{0}" and "{1}".\n'
                'Are they the same apartment type?'.format(src.Name, view.Name),
                exitscript=True)

# elements with no twin in the reference view -> learned rules (optional)
rule_jobs = []
if unmatched and ruleset.rules:
    ans = forms.alert(
        u'{0} element(s) were matched to "{1}".\n{2} element(s) have no '
        u'tagged twin there.\n\nTag those with the learned rules too?'
        .format(len(matched), src.Name, len(unmatched)),
        options=['Yes', 'No (only exact copies)'])
    if ans == 'Yes':
        cache = vt.tag_symbol_cache(doc)
        for el in unmatched:
            sig = vt.element_signature(el)
            if ruleset.should_skip(sig):
                continue
            rule = ruleset.match(sig,
                                 allow_category=vt.ALLOW_CATEGORY_FALLBACK)
            if rule is None:
                continue
            sym = vt.resolve_tag_symbol(doc, rule, cache)
            if sym is None:
                continue
            rule_jobs.append({'el': el, 'symbol': sym,
                              'leader': rule.get('has_leader', False),
                              'orientation': rule.get('orientation',
                                                      'Horizontal'),
                              'offset': rule.get('offset', [0.0, 0.0]),
                              'rule': rule})

with revit.Transaction('VDC Copy Tags'):
    created, empty_els, failed = vt.place_tags(doc, view, jobs + rule_jobs,
                                               examples=ruleset.examples)
vt.record_created(created)

# ---- report --------------------------------------------------------------
output.print_md(u'# VDC — Copy Tags')
output.print_md(u'**{0}** → **{1}**'.format(src.Name, view.Name))
output.print_md(u'- Shift between plans: dX = {0:.0f} mm, dY = {1:.0f} mm '
                u'({2} votes)'.format(tx * 304.8, ty * 304.8, votes))
output.print_md(u'- Elements matched 1:1: **{0}**'.format(len(matched)))
output.print_md(u'- Tags created: **{0}** ({1} by learned rules)'
                .format(len(created), len(rule_jobs)))
output.print_md(u'- Already tagged (skipped): **{0}**'.format(len(already)))
output.print_md(u'- Blank/"?" removed: **{0}**'.format(len(empty_els)))
if failed:
    output.print_md(u'- ⚠ Revit placement errors: **{0}**'.format(len(failed)))
if unmatched:
    rows = []
    for el in unmatched[:60]:
        s = vt.element_signature(el)
        rows.append([output.linkify(el.Id), s['category'], s['family'],
                     s['type']])
    output.print_table(rows, title=u'No twin in reference view (first 60)',
                       columns=['Element', 'Category', 'Family', 'Type'])
