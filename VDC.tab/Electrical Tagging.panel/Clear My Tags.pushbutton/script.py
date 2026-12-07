# -*- coding: utf-8 -*-
"""Remove only the tags this tool placed, from the active view."""
#pylint: disable=import-error,invalid-name,broad-except
from __future__ import print_function

from pyrevit import script, revit, forms

import vdc_tagger as vt


doc = revit.doc

forms.check_modeldoc(doc=doc, exitscript=True)

view = doc.ActiveView
tags = vt.marked_tags(doc, view)

if not tags:
    forms.alert('No auto-placed VDC tags were found in the active view.',
                exitscript=True)

if not forms.alert(
        'Delete {0} auto-placed tag(s) from view "{1}"?\n\n'
        'Manually-placed tags will not be affected.'
        .format(len(tags), view.Name),
        yes=True, no=True):
    script.exit()

tag_ids = [t.Id for t in tags]
with revit.Transaction('VDC Clear My Tags'):
    for tid in tag_ids:
        try:
            doc.Delete(tid)
        except Exception:
            pass

forms.alert('Removed {0} auto-placed tag(s).'.format(len(tag_ids)))
