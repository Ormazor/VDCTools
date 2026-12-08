# -*- coding: utf-8 -*-
"""Learn from the tags you fixed in the active plan after Auto Tag / Copy Tags.

Workflow: Auto Tag a plan -> move / retype only the tags you don't like ->
run this. Moved tags become strong examples ("in this situation, put it
HERE"), tags you left alone become weak ones, a changed tag type becomes the
type for that element signature. Read-only on the model: it only updates the
rules file.
"""
#pylint: disable=import-error,invalid-name,broad-except
from __future__ import print_function

from pyrevit import script, revit, forms

import vdc_tagger as vt


doc = revit.doc
output = script.get_output()

forms.check_modeldoc(doc=doc, exitscript=True)

view = doc.ActiveView
if view is None or view.IsTemplate:
    forms.alert('Open the plan you corrected, then run Learn Corrections.',
                exitscript=True)

rules_path = script.get_document_data_file(file_id='vdc_tagrules',
                                           file_ext='json')
ruleset = vt.RuleSet.load(rules_path)
if not ruleset.rules:
    forms.alert('No rules found. Run "Learn Rules" on a tagged plan first.',
                exitscript=True)

stats = vt.learn_corrections(doc, view, ruleset)
if not stats['examples'] and not stats['retyped']:
    forms.alert('No usable tags found in this view.', exitscript=True)
ruleset.save(rules_path)

# ---- report --------------------------------------------------------------
output.print_md(u'# VDC Electrical Tagger — Learn Corrections')
output.print_md(u'View: **{0}**'.format(view.Name))
output.print_md(u'- Tags you **moved** (strong examples): **{0}**'
                .format(stats['moved']))
output.print_md(u'- Auto tags you left in place (accepted): **{0}**'
                .format(stats['kept']))
output.print_md(u'- Your own tags in this view: **{0}**'
                .format(stats['manual']))
output.print_md(u'- Tag **types** you changed (now the rule): **{0}**'
                .format(stats['retyped']))
if stats['deleted']:
    output.print_md(u'- Auto tags you deleted: **{0}** _(not learned — if a '
                    u'family should never be tagged, untag it in the '
                    u'reference plan and re-run Learn Rules)_'
                    .format(stats['deleted']))
output.print_md(u'- Examples now stored from this view: **{0}** '
                u'(total in rules: **{1}**)'
                .format(stats['examples'], len(ruleset.examples)))
if stats['moved_list']:
    rows = []
    for el in stats['moved_list'][:40]:
        sig = vt.element_signature(el)
        rows.append([output.linkify(el.Id), sig['family'], sig['type']])
    output.print_table(table_data=rows, title='Moved tags (first 40)',
                       columns=['Element', 'Family', 'Type'])
output.print_md(u'_Next Auto Tag / Copy Tags runs place each tag like the '
                u'most similar example (same family, similar neighbouring '
                u'devices). Running this again on the same plan updates its '
                u'examples instead of adding duplicates._')
