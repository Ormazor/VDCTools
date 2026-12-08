# -*- coding: utf-8 -*-
"""Review learned rules: enable/disable, inspect conflicts, edit the file."""
#pylint: disable=import-error,invalid-name,broad-except
from __future__ import print_function

import os

from pyrevit import script, revit, forms

import vdc_tagger as vt

import clr
clr.AddReference('System.Windows.Forms')
clr.AddReference('System.Drawing')
from System.Windows import Forms  #pylint: disable=wrong-import-position
from System import Drawing        #pylint: disable=wrong-import-position,unused-import


doc = revit.doc
forms.check_modeldoc(doc=doc, exitscript=True)

rules_path = script.get_document_data_file(file_id='vdc_tagrules',
                                           file_ext='json')
ruleset = vt.RuleSet.load(rules_path)
if not ruleset.rules:
    forms.alert('No rules yet. Run "Learn Rules" on a tagged view first.',
                exitscript=True)


def rule_label(r):
    sig = r['signature']
    mark = '  [CONFLICT]' if r.get('ambiguous') else ''
    sysv = (u' | ' + sig['system']) if sig.get('system') else ''
    if sig.get('comment'):
        sysv += u' | "{0}"'.format(sig['comment'])
    return u'{0} | {1} | {2}{3}   ->   {4}:{5}  (x{6}){7}'.format(
        sig['category'], sig['family'], sig['type'], sysv,
        r['tag_family'], r['tag_type_name'], r['sample_count'], mark)


class ConfigForm(Forms.Form):
    def __init__(self, rules, path):
        self.rules = rules
        self.path = path
        self.saved = False

        self.Text = 'VDC Tagger - Rules Config'
        self.Width = 760
        self.Height = 520
        self.StartPosition = Forms.FormStartPosition.CenterScreen

        lbl = Forms.Label()
        lbl.Text = 'Checked = ENABLED. Uncheck a rule to stop it from being ' \
                   'applied by Auto Tag.'
        lbl.SetBounds(12, 8, 720, 20)
        self.Controls.Add(lbl)

        self.clb = Forms.CheckedListBox()
        self.clb.SetBounds(12, 34, 726, 396)
        self.clb.CheckOnClick = True
        self.clb.HorizontalScrollbar = True
        self.clb.Anchor = (Forms.AnchorStyles.Top | Forms.AnchorStyles.Bottom |
                           Forms.AnchorStyles.Left | Forms.AnchorStyles.Right)
        for i, r in enumerate(self.rules):
            self.clb.Items.Add(rule_label(r))
            self.clb.SetItemChecked(i, bool(r.get('enabled', True)))
        self.Controls.Add(self.clb)

        self._add_button('Save', 12, self._on_save,
                         Forms.AnchorStyles.Bottom | Forms.AnchorStyles.Left)
        self._add_button('Open rules file...', 120, self._on_open_json,
                         Forms.AnchorStyles.Bottom | Forms.AnchorStyles.Left,
                         width=160)
        self._add_button('Cancel', 636, self._on_cancel,
                         Forms.AnchorStyles.Bottom | Forms.AnchorStyles.Right)

    def _add_button(self, text, x, handler, anchor, width=100):
        btn = Forms.Button()
        btn.Text = text
        btn.SetBounds(x, 440, width, 32)
        btn.Anchor = anchor
        btn.Click += handler
        self.Controls.Add(btn)

    def _on_save(self, sender, args):
        for i, r in enumerate(self.rules):
            r['enabled'] = self.clb.GetItemChecked(i)
        self.saved = True
        self.Close()

    def _on_open_json(self, sender, args):
        # External edits are authoritative: close without overwriting.
        self.saved = False
        try:
            os.startfile(self.path)
        except Exception:
            pass
        self.Close()

    def _on_cancel(self, sender, args):
        self.saved = False
        self.Close()


form = ConfigForm(ruleset.rules, rules_path)
form.ShowDialog()

if form.saved:
    ruleset.save(rules_path)
    n_on = sum(1 for r in ruleset.rules if r.get('enabled', True))
    forms.alert('Saved. {0} of {1} rule(s) enabled.'
                .format(n_on, len(ruleset.rules)))
