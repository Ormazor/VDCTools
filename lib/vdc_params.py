# -*- coding: utf-8 -*-
"""Parameter lookup that disambiguates duplicate parameter names.

`Element.LookupParameter(name)` returns only the FIRST parameter with that
name, so when a linked model has two parameters called e.g. "Circuit Number"
(a built-in one and a shared one the consultant fills), it may return the
wrong one. These helpers use `Element.GetParameters(name)` — which returns
ALL matches — and pick the desired one, preferring a SHARED parameter that
carries a value.
"""
#pylint: disable=import-error,broad-except
from pyrevit import DB


def _matches(el, name):
    try:
        return [p for p in el.GetParameters(name) if p is not None]
    except Exception:
        return []


def pick_param(el, names, prefer_shared=True):
    """Best Parameter matching any of `names`.

    Preference: a shared parameter outranks a non-shared one (when
    prefer_shared), and having a value outranks being empty. Returns the
    single match for a uniquely-named parameter (same as LookupParameter),
    or None if nothing matches.
    """
    cands = []
    for nm in names:
        cands.extend(_matches(el, nm))
    if not cands:
        return None

    def score(p):
        s = 0
        try:
            if prefer_shared and p.IsShared:
                s += 2
        except Exception:
            pass
        try:
            if p.HasValue:
                s += 1
        except Exception:
            pass
        return s

    cands.sort(key=score, reverse=True)
    return cands[0]


def pick_shared_param(el, names):
    """A SHARED parameter matching one of `names` (a value-carrying one
    preferred), or None if the element has no shared parameter by that name."""
    best = None
    for nm in names:
        for p in _matches(el, nm):
            try:
                if not p.IsShared:
                    continue
            except Exception:
                continue
            if best is None:
                best = p
            try:
                if p.HasValue and not best.HasValue:
                    best = p
            except Exception:
                pass
    return best


def read_value(p):
    """String value of a parameter across storage types ('' if empty/None)."""
    if p is None:
        return u''
    try:
        st = p.StorageType
        if st == DB.StorageType.Double:
            return p.AsValueString() or u'{0:.3f}'.format(p.AsDouble())
        if st == DB.StorageType.Integer:
            return p.AsValueString() or u'{0}'.format(p.AsInteger())
        return p.AsValueString() or p.AsString() or u''
    except Exception:
        return u''
