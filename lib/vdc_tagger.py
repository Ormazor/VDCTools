# -*- coding: utf-8 -*-
"""Core logic for the VDC Electrical Tagger.

Shared by all pushbuttons: element signatures, the learned rule-set,
learning from a tagged view, and applying (placing) IndependentTags.

Target: Revit 2022+ (new IndependentTag.Create signature with tagTypeId).
Written for IronPython 2.7 (pyRevit default engine).
"""
#pylint: disable=import-error,invalid-name,broad-except
from __future__ import print_function

import json
import math
import re

from pyrevit import DB


# A tag is "meaningful" if it shows a real value: a digit (e.g. a height like
# "H = 155") or a Hebrew description. A bare label such as "H = " (which Revit
# renders as "?" on screen) has neither and is treated as empty.
_TAG_VALUE_RE = re.compile(u'[0-9֐-׿]')


# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #

# Comment written on every tag this tool places, so "Clear My Tags" can find
# exactly the tags it created and never touch manual tags.
MARKER = 'VDC_AUTOTAG'

RULES_VERSION = 2

# Electrical / low-voltage categories we consider "taggable" by default.
# Tune this list to match your discipline scope.
ELEC_BICS = [
    DB.BuiltInCategory.OST_ElectricalFixtures,
    DB.BuiltInCategory.OST_LightingFixtures,
    DB.BuiltInCategory.OST_ElectricalEquipment,
    DB.BuiltInCategory.OST_LightingDevices,
    DB.BuiltInCategory.OST_CommunicationDevices,
    DB.BuiltInCategory.OST_DataDevices,
    DB.BuiltInCategory.OST_FireAlarmDevices,
    DB.BuiltInCategory.OST_NurseCallDevices,
    DB.BuiltInCategory.OST_SecurityDevices,
    DB.BuiltInCategory.OST_TelephoneDevices,
    DB.BuiltInCategory.OST_Conduit,
    DB.BuiltInCategory.OST_CableTray,
]

# --- placement tuning (all lengths scale with the view scale) --------------
# Leader policy: 'never' = never draw a leader (place the tag next to the
# symbol, matching the manual style); 'smart' = leader only when a tag must be
# pushed far to avoid overlap; 'always'.
LEADER_MODE = 'never'
# When True, elements whose exact family/type was not seen while learning are
# still tagged using the dominant rule of their category. This gives full
# coverage but will show "?" on any element that lacks the parameter the tag
# displays (e.g. mounting height). Set False to tag ONLY elements whose
# family/type was learned (clean content, lower coverage).
# The user's methodology IS category-based (one tag type per category), so
# this is on by default.
ALLOW_CATEGORY_FALLBACK = True
# Remove tags that come out blank / "?" because the element lacks the
# parameter the tag displays; those elements are reported as "needs data".
SKIP_EMPTY_TAGS = True
# Placement mode:
#   'oriented' = offset ALONG the wall (the element's hand axis, perpendicular
#                to its facing) by the learned distance, on the learned side;
#                tag text stays horizontal. Devices on top/bottom walls get the
#                tag to the side; devices on left/right walls get it above/below.
#   'right'    = always to the right of the symbol (legacy).
#   'learned'  = raw learned local-frame offset (legacy).
PLACE_MODE = 'oriented'
# How far past the symbol's bounding-box edge to place the tag, in view units.
_CLEAR_GAP_MULT = 0.6
# Gap to the right of the symbol's bounding box, in view units ('right' mode).
_RIGHT_GAP_MULT = 1.0
# Gentle de-overlap: nudge tags apart. Off by default so tags stay strictly
# right-aligned with their symbol.
RELAX_ENABLED = False
# Default direction to drop a tag when no offset was learned (unit vector).
DEFAULT_DIR = (0.7071, 0.7071)
# Multipliers of the view "unit" (see view_unit): tag drop distance, gap kept
# between tags, max distance a tag may travel from its learned spot, spread
# step, and the displacement beyond which 'smart' mode turns on a leader.
_DROP_MULT = 0.9
_PAD_MULT = 0.05
_MAXR_MULT = 1.5
_STEP_MULT = 0.4
_LEADER_MULT = 1.5
_RELAX_PASSES = 60


# --------------------------------------------------------------------------- #
# Small API-compatibility helpers (2022 -> 2025)
# --------------------------------------------------------------------------- #

def eid_int(element_id):
    """Return the integer value of an ElementId across Revit versions.

    Wrapped in int() so a .NET Int64 (Revit 2024+ `.Value`) becomes a native
    Python int -> JSON serializable and hashable in sets/dicts.
    """
    try:
        v = element_id.Value             # Revit 2024+ (Int64)
    except AttributeError:
        v = element_id.IntegerValue      # Revit 2022/2023 (Int32)
    return int(v)


def make_eid(value):
    """Build an ElementId from an int (valid for regular element ids)."""
    return DB.ElementId(int(value))


def get_name(el):
    try:
        return el.Name
    except Exception:
        try:
            return DB.Element.Name.GetValue(el)
        except Exception:
            return ''


def get_family_name(el):
    """Best-effort family name for both component and system families."""
    try:
        if hasattr(el, 'Symbol') and el.Symbol is not None:
            return el.Symbol.Family.Name
    except Exception:
        pass
    p = el.get_Parameter(DB.BuiltInParameter.ELEM_FAMILY_PARAM)
    if p:
        v = p.AsValueString() or p.AsString()
        if v:
            return v
    try:
        t = el.Document.GetElement(el.GetTypeId())
        if t is not None:
            return get_name(t)
    except Exception:
        pass
    return ''


def element_point(el):
    """A representative point for the element in model coordinates."""
    loc = el.Location
    if isinstance(loc, DB.LocationPoint):
        return loc.Point
    if isinstance(loc, DB.LocationCurve):
        return loc.Curve.Evaluate(0.5, True)
    bb = el.get_BoundingBox(None)
    if bb is not None:
        return (bb.Min + bb.Max) * 0.5
    return None


def element_frame(el):
    """Return the element's local (hand, facing) unit axes in the view plane.

    For a point-based instance the offset of a tag is learned/applied in this
    frame, so a tag placed "into the room / along the wall" follows each
    element's rotation. Falls back to world X/Y for elements without a
    meaningful orientation (e.g. ceiling lights, curves).
    """
    try:
        h = el.HandOrientation
        f = el.FacingOrientation
        hn = math.hypot(h.X, h.Y)
        fn = math.hypot(f.X, f.Y)
        if hn > 1e-6 and fn > 1e-6:
            return (h.X / hn, h.Y / hn), (f.X / fn, f.Y / fn)
    except Exception:
        pass
    return (1.0, 0.0), (0.0, 1.0)


def to_local(offset_x, offset_y, frame):
    """Project a world XY offset onto the element's local (hand, facing) axes."""
    (hx, hy), (fx, fy) = frame
    return offset_x * hx + offset_y * hy, offset_x * fx + offset_y * fy


def to_world(local_h, local_f, frame):
    """Rebuild a world XY offset from local (hand, facing) components."""
    (hx, hy), (fx, fy) = frame
    return local_h * hx + local_f * fx, local_h * hy + local_f * fy


# --------------------------------------------------------------------------- #
# Signatures
# --------------------------------------------------------------------------- #

def element_signature(el):
    """Build the (category, family, type, system) signature of an element.

    'system' is a secondary discriminator (electrical panel of the element's
    circuit) and is allowed to be empty.
    """
    cat = el.Category.Name if el.Category is not None else ''
    fam = get_family_name(el)
    typ = get_name(el)
    system = ''
    try:
        p = el.get_Parameter(DB.BuiltInParameter.RBS_ELEC_CIRCUIT_PANEL_PARAM)
        if p and p.HasValue:
            system = p.AsString() or ''
    except Exception:
        pass
    return {'category': cat, 'family': fam, 'type': typ, 'system': system}


def sig_key(sig, with_system=True):
    parts = [sig.get('category', ''), sig.get('family', ''), sig.get('type', '')]
    if with_system:
        parts.append(sig.get('system', '') or '')
    return u'|'.join([p or '' for p in parts])


# --------------------------------------------------------------------------- #
# Rule set
# --------------------------------------------------------------------------- #

class RuleSet(object):
    """A collection of learned tagging rules, keyed by element signature."""

    def __init__(self, rules=None):
        self.rules = rules or []
        self._index = None

    # ---- persistence -----------------------------------------------------
    @classmethod
    def load(cls, path):
        import os.path as op
        if not op.isfile(path):
            return cls([])
        try:
            with open(path, 'r') as f:
                data = json.load(f)
            return cls(data.get('rules', []))
        except Exception:
            return cls([])

    def save(self, path):
        with open(path, 'w') as f:
            json.dump({'version': RULES_VERSION, 'rules': self.rules},
                      f, indent=2)

    # ---- lookup ----------------------------------------------------------
    def _build_index(self):
        full, base, cat = {}, {}, {}
        for r in self.rules:
            if not r.get('enabled', True):
                continue
            sig = r['signature']
            full[sig_key(sig, True)] = r
            bk = sig_key(sig, False)
            # keep the rule with the most samples as the base fallback
            if bk not in base or r.get('sample_count', 0) > \
                    base[bk].get('sample_count', 0):
                base[bk] = r
            # dominant rule per category (its tag type is the category default)
            c = sig.get('category', '')
            if c and (c not in cat or r.get('sample_count', 0) >
                      cat[c].get('sample_count', 0)):
                cat[c] = r
        self._index = (full, base, cat)

    def match_detail(self, sig, allow_category=True):
        """Return (rule, level) for a signature.

        level is 'exact' (category|family|type|system), 'base'
        (category|family|type), 'category' (any element of that category —
        the user's tag type is category-driven), or None.
        """
        if self._index is None:
            self._build_index()
        full, base, cat = self._index
        r = full.get(sig_key(sig, True))
        if r is not None:
            return r, 'exact'
        r = base.get(sig_key(sig, False))
        if r is not None:
            return r, 'base'
        if allow_category:
            r = cat.get(sig.get('category', ''))
            if r is not None:
                return r, 'category'
        return None, None

    def match(self, sig, allow_category=True):
        """Return the best rule for a signature, or None."""
        return self.match_detail(sig, allow_category=allow_category)[0]


def _merge_two_rules(a, b):
    """Combine two rules for the same signature (weighted by sample_count)."""
    na = a.get('sample_count', 0)
    nb = b.get('sample_count', 0)
    n = (na + nb) or 1
    ao = a.get('offset', [0.0, 0.0])
    bo = b.get('offset', [0.0, 0.0])
    off = [(ao[0] * na + bo[0] * nb) / n, (ao[1] * na + bo[1] * nb) / n]
    dom = b if nb > na else a          # the more-sampled rule wins tag type
    return {
        'signature': a['signature'],
        'tag_family': dom['tag_family'],
        'tag_type_name': dom['tag_type_name'],
        'tag_type_id': dom.get('tag_type_id'),
        'offset': off,
        'has_leader': dom.get('has_leader', False),
        'orientation': dom.get('orientation', 'Horizontal'),
        'sample_count': n,
        'ambiguous': bool(a.get('ambiguous') or b.get('ambiguous') or
                          a['tag_type_name'] != b['tag_type_name']),
        'enabled': a.get('enabled', True) and b.get('enabled', True),
        'alternatives': a.get('alternatives', []),
    }


def merge_rulesets(base_rules, new_rules):
    """Accumulate new_rules into base_rules, combining same-signature rules."""
    by_key = {}
    order = []
    for r in base_rules:
        k = sig_key(r['signature'], True)
        by_key[k] = r
        order.append(k)
    for nr in new_rules:
        k = sig_key(nr['signature'], True)
        if k in by_key:
            by_key[k] = _merge_two_rules(by_key[k], nr)
        else:
            by_key[k] = nr
            order.append(k)
    merged = [by_key[k] for k in order]
    merged.sort(key=lambda r: r.get('sample_count', 0), reverse=True)
    return merged


# --------------------------------------------------------------------------- #
# Learning
# --------------------------------------------------------------------------- #

def _tagged_element_ids(tag):
    """Local element ids a tag points at (multi-ref aware, 2022+)."""
    ids = []
    try:
        ids = list(tag.GetTaggedLocalElementIds())
    except Exception:
        try:
            ids = [tag.TaggedLocalElementId]
        except Exception:
            ids = []
    return [i for i in ids if i and eid_int(i) > 0]


def _accumulate(doc, view, acc):
    """Fold every IndependentTag in a view into the accumulator dict."""
    tags = DB.FilteredElementCollector(doc, view.Id) \
             .OfClass(DB.IndependentTag) \
             .WhereElementIsNotElementType() \
             .ToElements()

    for tag in tags:
        el_ids = _tagged_element_ids(tag)
        if not el_ids:
            continue
        el = doc.GetElement(el_ids[0])
        if el is None:
            continue
        pt = element_point(el)
        if pt is None:
            continue

        sig = element_signature(el)
        key = sig_key(sig, True)

        tag_sym = doc.GetElement(tag.GetTypeId())
        tag_family = tag_sym.Family.Name if tag_sym is not None else ''
        tag_type_name = get_name(tag_sym) if tag_sym is not None else ''
        tag_type_id = eid_int(tag.GetTypeId())

        # learn the head offset in the element's LOCAL frame, so placement
        # follows each element's orientation rather than a global direction
        try:
            head = tag.TagHeadPosition
            lh, lf = to_local(head.X - pt.X, head.Y - pt.Y, element_frame(el))
        except Exception:
            lh, lf = 0.0, 0.0

        try:
            has_leader = bool(tag.HasLeader)
        except Exception:
            has_leader = False
        try:
            orientation = str(tag.TagOrientation)
        except Exception:
            orientation = 'Horizontal'

        a = acc.get(key)
        if a is None:
            a = {'signature': sig, 'variants': {}}
            acc[key] = a
        vkey = u'{0}|{1}'.format(tag_family, tag_type_name)
        v = a['variants'].get(vkey)
        if v is None:
            v = {'tag_family': tag_family, 'tag_type_name': tag_type_name,
                 'tag_type_id': tag_type_id, 'count': 0,
                 'abs_hand_sum': 0.0, 'sign_votes': 0, 'facing_sum': 0.0,
                 'leader_count': 0, 'orientation': orientation}
            a['variants'][vkey] = v
        v['count'] += 1
        # aggregate magnitude + side separately so opposite sides don't cancel
        v['abs_hand_sum'] += abs(lh)
        if lh > 1e-9:
            v['sign_votes'] += 1
        elif lh < -1e-9:
            v['sign_votes'] -= 1
        v['facing_sum'] += lf
        if has_leader:
            v['leader_count'] += 1

def _finalize(acc):
    """Turn an accumulator into a sorted list of rules."""
    rules = []
    for key, a in acc.items():
        variants = sorted(a['variants'].values(),
                          key=lambda x: x['count'], reverse=True)
        dom = variants[0]
        n = dom['count']
        # distance along the wall (hand axis), and the dominant side, learned
        # separately so tags on opposite sides don't average to zero
        distance = dom['abs_hand_sum'] / n
        side = 1.0 if dom['sign_votes'] >= 0 else -1.0
        facing_comp = dom['facing_sum'] / n
        rule = {
            'signature': a['signature'],
            'tag_family': dom['tag_family'],
            'tag_type_name': dom['tag_type_name'],
            'tag_type_id': dom['tag_type_id'],
            'offset': [side * distance, facing_comp],
            'has_leader': dom['leader_count'] > (n / 2.0),
            'orientation': dom['orientation'],
            'sample_count': n,
            'ambiguous': len(variants) > 1,
            'enabled': True,
            'alternatives': [
                {'tag_family': v['tag_family'],
                 'tag_type_name': v['tag_type_name'],
                 'count': v['count']}
                for v in variants[1:]
            ],
        }
        rules.append(rule)
    rules.sort(key=lambda r: r['sample_count'], reverse=True)
    return RuleSet(rules)


def learn_from_views(doc, views):
    """Learn a merged RuleSet from one or more tagged views."""
    acc = {}
    for view in views:
        _accumulate(doc, view, acc)
    return _finalize(acc)


def learn_from_view(doc, view):
    """Learn a RuleSet from a single tagged view."""
    return learn_from_views(doc, [view])


# --------------------------------------------------------------------------- #
# Applying
# --------------------------------------------------------------------------- #

def collect_taggable(doc, view):
    """All taggable electrical elements visible in a view."""
    from System.Collections.Generic import List
    cats = List[DB.BuiltInCategory](ELEC_BICS)
    mcf = DB.ElementMulticategoryFilter(cats)
    return DB.FilteredElementCollector(doc, view.Id) \
             .WherePasses(mcf) \
             .WhereElementIsNotElementType() \
             .ToElements()


def existing_tagged_ids(doc, view):
    """Set of element-id ints already carrying an IndependentTag in the view."""
    tagged = set()
    tags = DB.FilteredElementCollector(doc, view.Id) \
             .OfClass(DB.IndependentTag) \
             .WhereElementIsNotElementType() \
             .ToElements()
    for tag in tags:
        for eid in _tagged_element_ids(tag):
            tagged.add(eid_int(eid))
    return tagged


def tag_symbol_cache(doc):
    """Map 'family|type' -> FamilySymbol for all annotation tag symbols."""
    cache = {}
    for sym in DB.FilteredElementCollector(doc).OfClass(DB.FamilySymbol) \
                 .ToElements():
        try:
            fam = sym.Family
            if fam is None or not fam.IsEditable:
                continue
            key = u'{0}|{1}'.format(fam.Name, get_name(sym))
            cache[key] = sym
        except Exception:
            continue
    return cache


def resolve_tag_symbol(doc, rule, cache):
    """Find the FamilySymbol for a rule's tag, by id then by name."""
    tid = rule.get('tag_type_id')
    if tid:
        e = doc.GetElement(make_eid(tid))
        if isinstance(e, DB.FamilySymbol):
            return e
    key = u'{0}|{1}'.format(rule.get('tag_family', ''),
                            rule.get('tag_type_name', ''))
    return cache.get(key)


def _orientation(name):
    return getattr(DB.TagOrientation, name or 'Horizontal',
                   DB.TagOrientation.Horizontal)


def view_unit(view):
    """A model-space length that scales with the drawing scale (~ tag size).

    1:50 -> 0.5 ft, 1:100 -> 1.0 ft. Used to size offsets, gaps and steps so
    the layout looks consistent regardless of the view scale.
    """
    try:
        scale = view.Scale or 100
    except Exception:
        scale = 100
    return max(scale, 1) * 0.01


def _oriented_head(el, view, pt, offset, unit):
    """Head position offset ALONG the wall (hand axis) on the learned side.

    When a learned offset exists it is used as-is (the user's manual placement
    IS the ground truth). The minimum-clearance fallback only applies when
    there is no learned offset (e.g. category-level rule with offset=0).
    BoundingBox is queried without a view so crop-region clipping doesn't
    corrupt the symbol half-width calculation (fixes issue #4).
    """
    (hx, hy), (fx, fy) = element_frame(el)
    oh = offset[0] if offset else 0.0
    of = offset[1] if (offset and len(offset) > 1) else 0.0
    if abs(oh) > 1e-9:
        # use the learned offset directly — don't override with min-clearance
        dist = oh
    else:
        # no learned offset: push clear of the symbol bounding box
        bb = el.get_BoundingBox(None)
        if bb is not None:
            half = 0.5 * (abs((bb.Max.X - bb.Min.X) * hx) +
                          abs((bb.Max.Y - bb.Min.Y) * hy))
        else:
            half = unit
        side = 1.0 if oh >= 0 else -1.0
        dist = side * (half + _CLEAR_GAP_MULT * unit)
    return DB.XYZ(pt.X + dist * hx + of * fx,
                  pt.Y + dist * hy + of * fy, pt.Z)


def _preassign_adjacent_sides(jobs, unit):
    """For pairs of aligned elements closer than 3× the view unit, ensure
    their tags start on OPPOSITE sides of the hand axis before placement.
    This reduces the overlap-correction work left to _flip_overlaps and
    prevents two adjacent outlets/switches from initially landing on the
    same side and creating a hard-to-resolve stack."""
    if len(jobs) < 2:
        return jobs
    threshold = 3.0 * unit
    modified = [list(j) for j in jobs]
    n = len(modified)
    pts = [element_point(j[0]) for j in modified]
    frames = [element_frame(j[0]) for j in modified]
    paired = set()

    for i in range(n):
        if pts[i] is None or i in paired:
            continue
        (hxi, hyi), _ = frames[i]
        off_i = list(modified[i][4]) if len(modified[i]) > 4 else [0.0, 0.0]

        for j in range(i + 1, n):
            if pts[j] is None or j in paired:
                continue
            dist = math.hypot(pts[j].X - pts[i].X, pts[j].Y - pts[i].Y)
            if dist > threshold:
                continue
            (hxj, hyj), _ = frames[j]
            # require aligned wall direction (dot product of hand vectors)
            if abs(hxi * hxj + hyi * hyj) < 0.85:
                continue
            off_j = list(modified[j][4]) if len(modified[j]) > 4 else [0.0, 0.0]
            mag_i = abs(off_i[0]) if abs(off_i[0]) > 1e-9 else unit
            mag_j = abs(off_j[0]) if abs(off_j[0]) > 1e-9 else mag_i
            # if same side (or no offset), flip j to the opposite side
            if off_i[0] * off_j[0] >= 0:
                modified[j][4] = [-mag_j,
                                   off_j[1] if len(off_j) > 1 else 0.0]
            paired.add(i)
            paired.add(j)
            break   # one partner per element is enough

    return [tuple(j) for j in modified]


def place_tags(doc, view, jobs, leader_mode=None):
    """Place a batch of tags, then spread them to remove overlaps.

    jobs: list of (element, FamilySymbol, force_leader, orientation_name,
    local_offset), where local_offset is the learned [hand, facing] offset in
    the element's own frame.

    Each tag is first dropped at its learned offset rotated into the target
    element's orientation, then relaxed apart using the tags' real bounding
    boxes (staying near the learned spot).

    Returns (created_tags, empty_elements): tags that would render "?" (the
    element lacks the parameter the tag shows) are removed when
    SKIP_EMPTY_TAGS is on, and their elements are returned so the caller can
    report which elements still need data.
    """
    if leader_mode is None:
        leader_mode = LEADER_MODE
    unit = view_unit(view)
    fallback = _DROP_MULT * unit
    gap = _RIGHT_GAP_MULT * unit
    fux, fuy = DEFAULT_DIR

    # pre-assign opposite sides for adjacent same-wall elements
    if PLACE_MODE == 'oriented':
        jobs = _preassign_adjacent_sides(jobs, unit)

    created = []
    els = []           # tagged element per created tag (parallel to created)
    init_heads = []    # the learned head position per created tag
    forced = []        # per-tag: rule said "always leader"
    failed_els = []    # elements where IndependentTag.Create threw
    for job in jobs:
        el, symbol, force_leader, orient = job[0], job[1], job[2], job[3]
        offset = job[4] if len(job) > 4 else None
        pt = element_point(el)
        if pt is None:
            continue
        if not symbol.IsActive:
            symbol.Activate()
            doc.Regenerate()
        if PLACE_MODE == 'oriented':
            head = _oriented_head(el, view, pt, offset, unit)
            tag_orient = DB.TagOrientation.Horizontal   # text always readable
        elif PLACE_MODE == 'right':
            bb = el.get_BoundingBox(view)
            if bb is not None:
                head = DB.XYZ(bb.Max.X + gap, (bb.Min.Y + bb.Max.Y) * 0.5, pt.Z)
            else:
                head = DB.XYZ(pt.X + (2.0 * unit), pt.Y, pt.Z)
            tag_orient = DB.TagOrientation.Horizontal
        elif offset and (abs(offset[0]) > 1e-9 or abs(offset[1]) > 1e-9):
            wx, wy = to_world(offset[0], offset[1], element_frame(el))
            head = DB.XYZ(pt.X + wx, pt.Y + wy, pt.Z)
            tag_orient = _orientation(orient)
        else:
            head = DB.XYZ(pt.X + fux * fallback, pt.Y + fuy * fallback, pt.Z)
            tag_orient = _orientation(orient)
        try:
            tag = DB.IndependentTag.Create(
                doc, symbol.Id, view.Id, DB.Reference(el),
                False, tag_orient, head)
        except Exception:
            failed_els.append(el)
            continue
        _set_marker(tag)
        created.append(tag)
        els.append(el)
        init_heads.append((head.X, head.Y))
        forced.append(bool(force_leader))

    doc.Regenerate()   # so tag text + bounding boxes are computed

    # drop tags that render empty / "?" (element is missing the tagged data)
    empty_elements = []
    if SKIP_EMPTY_TAGS and created:
        keep_c, keep_e, keep_h, keep_f = [], [], [], []
        for i, tag in enumerate(created):
            if _tag_is_empty(tag):
                empty_elements.append(els[i])
                try:
                    doc.Delete(tag.Id)
                except Exception:
                    pass
            else:
                keep_c.append(tag)
                keep_e.append(els[i])
                keep_h.append(init_heads[i])
                keep_f.append(forced[i])
        created, els, init_heads, forced = keep_c, keep_e, keep_h, keep_f
        doc.Regenerate()

    if PLACE_MODE == 'oriented' and created:
        _flip_overlaps(doc, view, created, els, unit)
    elif RELAX_ENABLED and created:
        _relax_overlaps(doc, view, created, init_heads, forced, unit,
                        leader_mode)
    return created, empty_elements, failed_els


_FLIP_PASSES = 4   # maximum flip iterations before giving up


def _flip_overlaps(doc, view, tags, els, unit):
    """Move overlapping tags to the OTHER side of their symbol, up to
    _FLIP_PASSES rounds so that a flip which uncovers a new overlap can be
    resolved in the next pass."""
    n = len(tags)
    pad = _PAD_MULT * unit
    rects = [_tag_rect(t, view) for t in tags]

    for _ in range(_FLIP_PASSES):
        changed = False
        for i in range(n):
            if rects[i] is None:
                continue
            if not any(j != i and rects[j] is not None and
                       _rects_overlap(rects[i], rects[j], pad)
                       for j in range(n)):
                continue
            pt = element_point(els[i])
            if pt is None:
                continue
            (hx, hy), (fx, fy) = element_frame(els[i])
            try:
                head = tags[i].TagHeadPosition
            except Exception:
                continue
            dh = (head.X - pt.X) * hx + (head.Y - pt.Y) * hy
            df = (head.X - pt.X) * fx + (head.Y - pt.Y) * fy
            # candidate positions to try: flip hand, flip facing, flip both
            candidates = [
                (pt.X - dh * hx + df * fx,  pt.Y - dh * hy + df * fy),   # flip hand
                (pt.X + dh * hx - df * fx,  pt.Y + dh * hy - df * fy),   # flip facing
                (pt.X - dh * hx - df * fx,  pt.Y - dh * hy - df * fy),   # flip both
            ]
            for nx, ny in candidates:
                mvx, mvy = nx - head.X, ny - head.Y
                newrect = [rects[i][0] + mvx, rects[i][1] + mvy,
                           rects[i][2] + mvx, rects[i][3] + mvy]
                if any(j != i and rects[j] is not None and
                       _rects_overlap(newrect, rects[j], pad)
                       for j in range(n)):
                    continue
                try:
                    tags[i].TagHeadPosition = DB.XYZ(nx, ny, head.Z)
                    rects[i] = newrect
                    changed = True
                except Exception:
                    pass
                break
        if not changed:
            break
        doc.Regenerate()
        rects = [_tag_rect(t, view) for t in tags]


def _tag_is_empty(tag):
    """True if the tag shows no real value.

    Revit renders a missing label value as "?" on screen, but TagText returns
    just the static label (e.g. 'H = '). So a tag counts as meaningful only if
    its text contains a digit (a value like a height) or a Hebrew description;
    otherwise it is only a label / placeholder and should be dropped.
    """
    try:
        txt = tag.TagText
    except Exception:
        return False   # can't tell -> keep the tag
    if not txt:
        return True
    return _TAG_VALUE_RE.search(txt) is None


def _tag_rect(tag, view):
    bb = tag.get_BoundingBox(view)
    if bb is None:
        return None
    return [bb.Min.X, bb.Min.Y, bb.Max.X, bb.Max.Y]


def _rects_overlap(a, b, pad):
    return not (a[2] + pad < b[0] or b[2] + pad < a[0] or
                a[3] + pad < b[1] or b[3] + pad < a[1])


def _relax_overlaps(doc, view, tags, init_heads, forced, unit, leader_mode):
    """Push overlapping tag heads apart in memory, then commit positions.

    Moving a tag head translates its whole bounding box by the same vector,
    so the spread is simulated in memory (no per-step Regenerate) and only
    the final positions are written back. Each head is kept within max_r of
    its learned position (init_heads) so tags don't wander off their element.
    """
    n = len(tags)
    if n == 0:
        return
    pad = _PAD_MULT * unit
    max_r = _MAXR_MULT * unit
    step = _STEP_MULT * unit

    heads = []
    rects = []
    for t in tags:
        try:
            heads.append(t.TagHeadPosition)
        except Exception:
            heads.append(None)
        rects.append(_tag_rect(t, view))

    # work on a flat mutable copy of head XY
    hx = [h.X if h else None for h in heads]
    hy = [h.Y if h else None for h in heads]

    for _ in range(_RELAX_PASSES):
        moved_any = False
        for i in range(n):
            if rects[i] is None or hx[i] is None:
                continue
            pvx = pvy = 0.0
            overlaps_any = False
            cix = (rects[i][0] + rects[i][2]) * 0.5
            ciy = (rects[i][1] + rects[i][3]) * 0.5
            for j in range(n):
                if j == i or rects[j] is None:
                    continue
                if _rects_overlap(rects[i], rects[j], pad):
                    overlaps_any = True
                    cjx = (rects[j][0] + rects[j][2]) * 0.5
                    cjy = (rects[j][1] + rects[j][3]) * 0.5
                    dx = cix - cjx
                    dy = ciy - cjy
                    d = math.hypot(dx, dy) or 0.001
                    pvx += dx / d
                    pvy += dy / d
            if not overlaps_any:
                continue
            if pvx == 0.0 and pvy == 0.0:
                # perfectly coincident tags: break symmetry deterministically
                ang = i * 2.399963229728653   # golden angle (radians)
                pvx, pvy = math.cos(ang), math.sin(ang)
            d = math.hypot(pvx, pvy) or 0.001
            nx = hx[i] + (pvx / d) * step
            ny = hy[i] + (pvy / d) * step
            # keep within max_r of the learned head position
            ix, iy = init_heads[i]
            ddx, ddy = nx - ix, ny - iy
            dist = math.hypot(ddx, ddy)
            if dist > max_r:
                nx = ix + ddx / dist * max_r
                ny = iy + ddy / dist * max_r
            mvx, mvy = nx - hx[i], ny - hy[i]
            if abs(mvx) < 1e-9 and abs(mvy) < 1e-9:
                continue
            hx[i], hy[i] = nx, ny
            rects[i] = [rects[i][0] + mvx, rects[i][1] + mvy,
                        rects[i][2] + mvx, rects[i][3] + mvy]
            moved_any = True
        if not moved_any:
            break

    # commit final positions + leaders
    thresh = _LEADER_MULT * unit
    for i, t in enumerate(tags):
        if hx[i] is None:
            continue
        try:
            t.TagHeadPosition = DB.XYZ(hx[i], hy[i], heads[i].Z)
        except Exception:
            pass
        disp = math.hypot(hx[i] - init_heads[i][0], hy[i] - init_heads[i][1])
        if leader_mode == 'never':
            want_leader = False
        else:
            want_leader = forced[i] \
                or leader_mode == 'always' \
                or (leader_mode == 'smart' and disp > thresh)
        if want_leader:
            try:
                t.HasLeader = True
            except Exception:
                pass
    doc.Regenerate()


def _set_marker(tag):
    try:
        p = tag.get_Parameter(DB.BuiltInParameter.ALL_MODEL_INSTANCE_COMMENTS)
        if p is not None and not p.IsReadOnly:
            p.Set(MARKER)
    except Exception:
        pass


def is_marked(tag):
    try:
        p = tag.get_Parameter(DB.BuiltInParameter.ALL_MODEL_INSTANCE_COMMENTS)
        return p is not None and p.AsString() == MARKER
    except Exception:
        return False


def marked_tags(doc, view):
    """Every tag in the view that this tool placed."""
    out = []
    tags = DB.FilteredElementCollector(doc, view.Id) \
             .OfClass(DB.IndependentTag) \
             .WhereElementIsNotElementType() \
             .ToElements()
    for tag in tags:
        if is_marked(tag):
            out.append(tag)
    return out
