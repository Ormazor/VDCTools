# -*- coding: utf-8 -*-
"""Learn tagging rules from view(s) already tagged manually."""
#pylint: disable=import-error,invalid-name,broad-except
from __future__ import print_function

from pyrevit import script, revit, forms

import vdc_tagger as vt


doc = revit.doc
output = script.get_output()

forms.check_modeldoc(doc=doc, exitscript=True)

# Pick reference views. If nothing is selected, learn from the active view.
views = forms.select_views(
    title='Select tagged view(s) to learn from (Cancel = active view)',
    use_selection=True)
if not views:
    av = doc.ActiveView
    if av is None:
        forms.alert('No views selected and no active view.', exitscript=True)
    if av.IsTemplate:
        forms.alert(
            'The active view is a view template and cannot contain tags.\n\n'
            'Open a regular floor plan or ceiling plan that has been tagged, '
            'then run Learn Rules again.',
            exitscript=True)
    views = [av]

ruleset = vt.learn_from_views(doc, views)

if not ruleset.rules:
    forms.alert(
        'No annotation tags found in the selected view(s).\n\n'
        'Open or select a view you have already tagged manually, '
        'then run Learn Rules again.',
        exitscript=True)

rules_path = script.get_document_data_file(file_id='vdc_tagrules',
                                           file_ext='json')

# If a rule set already exists, offer to accumulate (learn apartment by
# apartment) instead of overwriting it.
new_count = len(ruleset.rules)
merged_note = ''
existing = vt.RuleSet.load(rules_path)
if existing.rules:
    choice = forms.alert(
        'Found {0} existing rule(s). Merge this new learning into them, '
        'or replace everything?'.format(len(existing.rules)),
        title='Learn Rules',
        options=['Merge (recommended)', 'Replace all'])
    if not choice:
        script.exit()
    if choice.startswith('Merge'):
        merged = vt.merge_rulesets(existing.rules, ruleset.rules)
        merged_note = ' (merged with {0} existing)'.format(len(existing.rules))
        new_examples = ruleset.examples
        ruleset = vt.RuleSet(merged, existing.skip_families |
                             ruleset.skip_families, existing.examples)
        ruleset.merge_examples(new_examples)
    else:
        # Replace all: keep what the user taught by correcting plans
        # (moved tags / changed tag types), drop everything else
        ruleset.adopt_corrections(existing.examples)
        for r in existing.rules:
            if r.get('user_override'):
                ruleset.override_type(r['signature'], r['tag_family'],
                                      r['tag_type_name'], r.get('tag_type_id'))

ruleset.save(rules_path)

# ---- report --------------------------------------------------------------
output.print_md('# VDC Electrical Tagger — Rules Learned')
output.print_md('Learned **{0}** new rule(s) from **{1}** view(s); '
                'rule set now holds **{2}**{3}.'
                .format(new_count, len(views), len(ruleset.rules), merged_note))
output.print_md('Saved to `{0}`'.format(rules_path))

rows = []
for r in ruleset.rules:
    sig = r['signature']
    rows.append([
        sig['category'],
        sig['family'],
        sig['type'],
        (sig['system'] or '-') + (u' "{0}"'.format(sig['comment'])
                                  if sig.get('comment') else u''),
        u'{0} : {1}'.format(r['tag_family'], r['tag_type_name']),
        r['sample_count'],
        u'⚠' if r['ambiguous'] else '',
    ])

output.print_table(
    table_data=rows,
    title='Learned Rules',
    columns=['Category', 'Family', 'Type', 'Comment',
             'Tag (family : type)', 'Samples', 'Conflict'])

ambiguous = [r for r in ruleset.rules if r['ambiguous']]
if ambiguous:
    output.print_md('## ⚠ Conflicting signatures — review in Rules Config')
    for r in ambiguous:
        sig = r['signature']
        alts = ', '.join(u'{0}:{1} (x{2})'.format(a['tag_family'],
                                                  a['tag_type_name'],
                                                  a['count'])
                         for a in r['alternatives'])
        output.print_md(
            u'- **{0} / {1}** → using **{2}:{3}** (x{4}); also seen: {5}'
            .format(sig['family'], sig['type'],
                    r['tag_family'], r['tag_type_name'],
                    r['sample_count'], alts))
