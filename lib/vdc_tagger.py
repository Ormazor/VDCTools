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

RULES_VERSION = 3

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

# Categories whose tag sits at a fixed WORLD offset regardless of the
# element's facing (ceiling lights: tag ~200 mm above in every room).
_NO_FACING_CAT_IDS = set([
    int(DB.BuiltInCategory.OST_LightingFixtures),
    int(DB.BuiltInCategory.OST_Ceilings),
])

# --- placement tuning (all lengths scale with the view scale) --------------
# Leader policy: 'learned' = leader exactly where the reference plan had one;
# 'never' = never draw a leader; 'smart' = leader only when a tag must be
# pushed far to avoid overlap; 'always'.
LEADER_MODE = 'learned'
# Tags start at the exact WORLD offset learned for the element's facing
# direction. When True, a tag that overlaps another one is flipped to the
# other side of its device / pushed further into the room (needed when the
# target apartment layout differs from the learned one). Set False to never
# move learned-position tags.
FLIP_LEARNED_TAGS = True
# Layout pass after placing (see _layout_tags): each tag goes to the spot
# learned from the reference plan (tag-box near edge from the wall + side),
# or the nearest free spot that doesn't cover another tag or a device symbol.
LAYOUT_ENABLED = True
# Calibrated on the user's own A2 plan (1:25): his tags reach ~40 mm into the
# drawn symbols and keep ~10 mm between tags.
_SYMBOL_TOL_MM = 40.0
_TAG_GAP_MM = 10.0
# Copy Tags From View: max distance (ft) between a target element and its
# translated source element to count as "the same element" (~30 cm).
TRANSFER_TOL = 1.0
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


def get_type_name(sym):
    """Type name of a FamilySymbol / ElementType.

    In IronPython + Revit 2025 `sym.Name` on a FamilySymbol often raises (the
    property is ambiguous), which left every learned tag_type_name EMPTY. Read
    the built-in type-name parameters instead, then fall back to get_name.
    """
    if sym is None:
        return ''
    for bip in (DB.BuiltInParameter.SYMBOL_NAME_PARAM,
                DB.BuiltInParameter.ALL_MODEL_TYPE_NAME):
        try:
            p = sym.get_Parameter(bip)
            if p is not None:
                v = p.AsString()
                if v:
                    return v
        except Exception:
            pass
    return get_name(sym)


def facing_bucket(el):
    """World direction the element faces, snapped to 0/90/180/270 ('none' if
    the element has no facing, e.g. ceilings).

    Tag offsets are learned per bucket in WORLD coordinates, so a plan with
    the same orientation as the learned one reproduces the tags exactly.
    """
    try:
        if el.Category is not None and \
                eid_int(el.Category.Id) in _NO_FACING_CAT_IDS:
            return 'none'
        f = el.FacingOrientation
        if math.hypot(f.X, f.Y) > 1e-6:
            ang = math.degrees(math.atan2(f.Y, f.X))
            return str(int(round(ang / 90.0)) * 90 % 360)
    except Exception:
        pass
    return 'none'


def _rotate(dx, dy, deg):
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    return dx * c - dy * s, dx * s + dy * c


def _box_local(r, deg):
    """[minX,minY,maxX,maxY] (relative to the device point) -> the same box in
    the device frame rotated by -deg: [aMin, cMin, aMax, cMax]."""
    pts = [_rotate(x, y, -deg) for x in (r[0], r[2]) for y in (r[1], r[3])]
    return [min(p[0] for p in pts), min(p[1] for p in pts),
            max(p[0] for p in pts), max(p[1] for p in pts)]


def _median(vals):
    s = sorted(vals)
    n = len(s)
    if n == 0:
        return 0.0
    return s[n // 2] if n % 2 else 0.5 * (s[n // 2 - 1] + s[n // 2])


def _robust_pair(first, second):
    """[median(first), voted side * median(|second|)] or None.

    Medians ignore the odd tag the user pushed elsewhere; the side is voted so
    tags drawn on both sides don't average onto the symbol."""
    if not first:
        return None
    votes = sum(1 for v in second if v > 1e-6) - \
        sum(1 for v in second if v < -1e-6)
    side = 1.0 if votes >= 0 else -1.0
    return [_median(first), side * _median([abs(v) for v in second])]


def _wmedian(pairs):
    """Weighted median of [(value, weight)] - always one of the values."""
    pairs = sorted(pairs)
    half = sum(w for _, w in pairs) * 0.5
    run = 0.0
    for v, w in pairs:
        run += w
        if run >= half:
            return v
    return pairs[-1][0] if pairs else 0.0


# --------------------------------------------------------------------------- #
# Context examples ("tag it like the most similar case you already tagged")
# --------------------------------------------------------------------------- #
# Instead of one average position per family, every tag in a reviewed plan is
# kept as an EXAMPLE together with the device's surroundings. A new device is
# tagged like the example whose surroundings are most similar (a lone socket
# like a lone socket, the end of a 3-gang stack like the end of a stack).

_CTX_RANGE = 1.2 / 0.3048       # neighbours further than ~1.2 m don't matter
_CTX_CLOSE = 0.4 / 0.3048       # "touching" neighbours (same stack)
# weights of example sources: a tag the user MOVED says the most
W_LEARNED = 1.0     # tag drawn by the user in a reference plan
W_MANUAL = 2.0      # user's own tag in a reviewed plan
W_KEPT = 0.5        # auto tag the user left where it was (implicit OK)
W_CORRECTED = 5.0   # auto tag the user moved -> explicit correction
CORRECTION_MOVE_MM = 15.0


def device_points(doc, view):
    """[(element id int, x, y)] of every point-based taggable device."""
    out = []
    for e in collect_taggable(doc, view):
        if isinstance(e, DB.FamilyInstance) and \
                isinstance(e.Location, DB.LocationPoint):
            p = element_point(e)
            if p is not None:
                out.append((eid_int(e.Id), p.X, p.Y))
    return out


def element_context(el, pt, bk, pts):
    """Surroundings of a device, in its own frame.

    Wall devices: [nearest neighbour to the -side, to the +side, in front
    (into the room), number of touching neighbours]. Neighbours behind the
    wall (other room) are ignored. 'none' devices: nearest in -X, +X, -Y, +Y
    plus touching count. Distances are capped at _CTX_RANGE.
    """
    me = eid_int(el.Id)
    R = _CTX_RANGE
    if bk != 'none':
        d = [R, R, R]
    else:
        d = [R, R, R, R]
    close = 0
    for i, x, y in pts:
        if i == me:
            continue
        dx, dy = x - pt.X, y - pt.Y
        dist = math.hypot(dx, dy)
        if dist > R or dist < 1e-6:
            continue
        if dist < _CTX_CLOSE:
            close += 1
        if bk != 'none':
            a, c = _rotate(dx, dy, -int(bk))
            if abs(c) >= abs(a):
                s = 0 if c < 0 else 1
            elif a > 0:
                s = 2
            else:
                continue                # behind the wall
        else:
            if abs(dx) >= abs(dy):
                s = 0 if dx < 0 else 1
            else:
                s = 2 if dy < 0 else 3
        d[s] = min(d[s], dist)
    return d + [min(close, 4)]


def _ctx_dist(p, q):
    if len(p) != len(q):
        return 99.0
    s = sum(abs(a - b) for a, b in zip(p[:-1], q[:-1])) / _CTX_RANGE
    return s + 0.5 * abs(p[-1] - q[-1])


def _ctx_mirror(c):
    """Same surroundings seen in a mirror (left <-> right)."""
    return [c[1], c[0]] + list(c[2:])


def tag_box_local(tag, view, pt, bk):
    """Tag-box position in the device frame: [near edge from wall, centre
    along wall] for wall devices, [centre dx, centre dy] otherwise."""
    try:
        tb = tag.get_BoundingBox(view)
    except Exception:
        tb = None
    if tb is None:
        return None
    r = [tb.Min.X - pt.X, tb.Min.Y - pt.Y, tb.Max.X - pt.X, tb.Max.Y - pt.Y]
    if bk != 'none':
        la = _box_local(r, int(bk))
        return [la[0], (la[1] + la[3]) * 0.5]
    return [(r[0] + r[2]) * 0.5, (r[1] + r[3]) * 0.5]


def make_example(tag, view, el, pts, weight, src):
    """A context example from an existing tag, or None (leader tags and
    tags without a box are not examples)."""
    try:
        if tag.HasLeader:
            return None
    except Exception:
        pass
    pt = element_point(el)
    if pt is None:
        return None
    bk = facing_bucket(el)
    box = tag_box_local(tag, view, pt, bk)
    if box is None:
        return None
    sig = element_signature(el)
    return {'fk': family_key(sig), 'flag': sig.get('system', '') or '',
            'wall': bk != 'none', 'ctx': element_context(el, pt, bk, pts),
            'box': box, 'w': weight, 'src': src, 'el': el.UniqueId}


def predict_box(examples, sig, bk, ctx):
    """Tag-box position copied from the most similar example(s), or None.

    Same family (+ comment flag when possible) only. Wall examples may be
    mirrored (a stack end on the left = a stack end on the right). Ties are
    settled by weight, so a corrected tag beats the original reference.
    """
    if not examples:
        return None
    wall = bk != 'none'
    fk = family_key(sig)
    flag = sig.get('system', '') or ''
    pool = [e for e in examples
            if e.get('fk') == fk and e.get('wall') == wall
            and e.get('flag', '') == flag]
    if not pool:
        pool = [e for e in examples
                if e.get('fk') == fk and e.get('wall') == wall]
    if not pool:
        return None
    scored = []
    for e in pool:
        box = e['box']
        d = _ctx_dist(ctx, e['ctx'])
        if wall:
            dm = _ctx_dist(ctx, _ctx_mirror(e['ctx']))
            if dm < d - 1e-6:
                d, box = dm, [box[0], -box[1]]
        scored.append((d, float(e.get('w', 1.0)), box))
    best = min(s[0] for s in scored)
    near = [s for s in scored if s[0] <= best + 0.25]
    return [_wmedian([(s[2][0], s[1]) for s in near]),
            _wmedian([(s[2][1], s[1]) for s in near])]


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


def ceiling_point(el):
    """A point guaranteed to lie INSIDE a ceiling's outline (its largest
    downward face): the bbox centre of L/U-shaped ceilings falls outside."""
    best, area = None, 0.0
    try:
        for go in el.get_Geometry(DB.Options()):
            if not isinstance(go, DB.Solid):
                continue
            for fc in go.Faces:
                if isinstance(fc, DB.PlanarFace) and fc.FaceNormal.Z < -0.9 \
                        and fc.Area > area:
                    best, area = fc, fc.Area
    except Exception:
        best = None
    if best is None:
        return None
    bb = best.GetBoundingBox()
    c = DB.UV((bb.Min.U + bb.Max.U) * 0.5, (bb.Min.V + bb.Max.V) * 0.5)
    if best.IsInside(c):
        return best.Evaluate(c)
    pick, pd = None, 1e9
    for i in range(1, 20):
        for j in range(1, 20):
            uv = DB.UV(bb.Min.U + (bb.Max.U - bb.Min.U) * i / 20.0,
                       bb.Min.V + (bb.Max.V - bb.Min.V) * j / 20.0)
            if not best.IsInside(uv):
                continue
            d = uv.DistanceTo(c)
            if d < pd:
                pick, pd = uv, d
    return best.Evaluate(pick) if pick is not None else None


def is_nested(el):
    """Shared nested sub-components (e.g. GEWISS boxes/plates inside a
    socket family) are never tagged."""
    try:
        return el.SuperComponent is not None
    except Exception:
        return False


def element_point(el):
    """A representative point for the element in model coordinates."""
    if el.Category is not None and \
            eid_int(el.Category.Id) == int(DB.BuiltInCategory.OST_Ceilings):
        p = ceiling_point(el)
        if p is not None:
            return p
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
    return {'category': cat, 'family': fam, 'type': typ,
            'system': comment_flag(el), 'comment': comment_text(el)}


def comment_text(el):
    """The element's Comments value (stripped), '' if none."""
    try:
        p = el.get_Parameter(DB.BuiltInParameter.ALL_MODEL_INSTANCE_COMMENTS)
        if p is not None:
            return (p.AsString() or u'').strip()
    except Exception:
        pass
    return u''


def _comment_key(sig):
    """Lookup key for rules bound to one specific Comment value."""
    return sig_key(sig, True) + u'|#' + (sig.get('comment') or u'')


def rule_key(rule):
    """Identity of a rule: its signature, plus the Comment value for rules
    bound to one (so they never merge into the generic rule)."""
    sig = rule['signature']
    return _comment_key(sig) if sig.get('comment') else sig_key(sig, True)


def comment_flag(el):
    """'C1' if the element has a Comment, else 'C0'.

    The VDC methodology picks the tag TYPE by it: an element with a Comment
    gets the "... Comment ..." tag variant (e.g. 'Comment + Elevation'),
    one without gets the plain variant (e.g. 'Elevation + מספר מעגל').
    """
    try:
        p = el.get_Parameter(DB.BuiltInParameter.ALL_MODEL_INSTANCE_COMMENTS)
        if p is not None and (p.AsString() or '').strip():
            return 'C1'
    except Exception:
        pass
    return 'C0'


def family_key(sig):
    return u'{0}|{1}'.format(sig.get('category', '') or '',
                             sig.get('family', '') or '')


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

    def __init__(self, rules=None, skip_families=None, examples=None):
        self.rules = rules or []
        # 'category|family' keys visible in the learned view(s) but never
        # tagged there (e.g. door bell, ceiling speaker) -> never auto-tag
        self.skip_families = set(skip_families or [])
        # context examples (see predict_box)
        self.examples = list(examples or [])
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
            return cls(data.get('rules', []), data.get('skip_families', []),
                       data.get('examples', []))
        except Exception:
            return cls([])

    def save(self, path):
        with open(path, 'w') as f:
            json.dump({'version': RULES_VERSION, 'rules': self.rules,
                       'skip_families': sorted(self.skip_families),
                       'examples': self.examples},
                      f, indent=1)

    # ---- examples / corrections ------------------------------------------
    def add_examples(self, examples, src):
        """Replace every example that came from view `src` with `examples`
        (re-running on the same plan updates instead of duplicating)."""
        self.examples = [e for e in self.examples if e.get('src') != src]
        self.examples.extend(examples)

    def merge_examples(self, other_examples):
        """Add examples from another rule set; theirs win per source view,
        but a tag the user corrected keeps its correction weight."""
        srcs = set(e.get('src') for e in other_examples)
        new = dict(((e.get('src'), e.get('el')), e) for e in other_examples)
        keep = []
        for e in self.examples:
            if e.get('src') not in srcs:
                keep.append(e)
                continue
            n = new.get((e.get('src'), e.get('el')))
            if n is not None and e.get('w', 1.0) > n.get('w', 1.0):
                n['w'] = e['w']
        self.examples = keep + list(other_examples)

    def adopt_corrections(self, old_examples):
        """Keep the user's corrections from an older rule set (Replace all)."""
        have = dict(((e.get('src'), e.get('el')), e) for e in self.examples)
        for e in old_examples:
            if e.get('w', 1.0) < W_CORRECTED:
                continue
            n = have.get((e.get('src'), e.get('el')))
            if n is None:
                self.examples.append(e)
            elif n.get('w', 1.0) < e['w']:
                n['w'] = e['w']

    def override_type(self, sig, tag_family, tag_type_name, tag_type_id):
        """The user changed an auto tag's type: from now on use that type for
        this exact signature (beats learned majorities, survives merges).

        If the element has a Comment, the override is bound to that Comment
        VALUE: same family/type with another comment keeps its own type."""
        sig = dict(sig)
        if not sig.get('comment'):
            sig.pop('comment', None)
        key = rule_key({'signature': sig})
        exact = None
        for r in self.rules:
            if rule_key(r) == key:
                exact = r
                break
        if exact is None:
            base = self.match(sig) or {}
            exact = dict(base)
            exact['signature'] = sig
            exact['sample_count'] = 1
            exact['alternatives'] = []
            exact['enabled'] = True
            self.rules.append(exact)
        changed = exact.get('tag_type_name') != tag_type_name or \
            exact.get('tag_family') != tag_family
        exact['tag_family'] = tag_family
        exact['tag_type_name'] = tag_type_name
        exact['tag_type_id'] = tag_type_id
        exact['user_override'] = True
        self._index = None
        return changed

    def should_skip(self, sig):
        """True if this family was seen untagged while learning."""
        fk = family_key(sig)
        if fk not in self.skip_families:
            return False
        return not any(family_key(r['signature']) == fk for r in self.rules)

    # ---- lookup ----------------------------------------------------------
    def _build_index(self):
        full, base, fam, cat, com = {}, {}, {}, {}, {}
        for r in self.rules:
            if not r.get('enabled', True):
                continue
            sig = r['signature']
            n = r.get('sample_count', 0)
            if sig.get('comment'):
                # bound to one Comment value: only used for that value
                com[_comment_key(sig)] = r
                # same family, other type, same Comment -> same tag type
                fk = u'fam|' + family_key(sig) + u'|#' + sig['comment']
                if fk not in com or n > com[fk].get('sample_count', 0):
                    com[fk] = r
                continue
            full[sig_key(sig, True)] = r
            bk = sig_key(sig, False)
            # keep the rule with the most samples as the base fallback
            if bk not in base or n > base[bk].get('sample_count', 0):
                base[bk] = r
            # dominant rule per family (+ per comment flag): same family,
            # other type -> same tag; then per category (last resort)
            flag = sig.get('system', '') or ''
            c = sig.get('category', '')
            for idx, k in ((fam, family_key(sig) + u'|' + flag),
                           (fam, family_key(sig)),
                           (cat, c + u'|' + flag),
                           (cat, c)):
                if c and (k not in idx or n > idx[k].get('sample_count', 0)):
                    idx[k] = r
        self._index = (full, base, fam, cat, com)

    def categories(self):
        return set(r['signature'].get('category', '') for r in self.rules
                   if r.get('enabled', True))

    def match_detail(self, sig, allow_category=True):
        """Return (rule, level) for a signature.

        level is 'comment' (a tag type bound to this exact Comment value),
        'exact' (category|family|type|system), 'base'
        (category|family|type), 'family' (same family, other type),
        'category' (any element of that category), or None.
        """
        if self._index is None:
            self._build_index()
        full, base, fam, cat, com = self._index
        if sig.get('comment'):
            # a tag type bound to this Comment value wins over everything
            r = com.get(_comment_key(sig)) or \
                com.get(u'fam|' + family_key(sig) + u'|#' + sig['comment'])
            if r is not None:
                return r, 'comment'
        r = full.get(sig_key(sig, True))
        if r is not None:
            return r, 'exact'
        r = base.get(sig_key(sig, False))
        if r is not None:
            return r, 'base'
        flag = sig.get('system', '') or ''
        r = fam.get(family_key(sig) + u'|' + flag) or fam.get(family_key(sig))
        if r is not None:
            return r, 'family'
        if allow_category:
            c = sig.get('category', '')
            r = cat.get(c + u'|' + flag) or cat.get(c)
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
    # ...unless the user corrected the type by hand (Learn Corrections)
    if a.get('user_override') and not b.get('user_override'):
        dom = a
    elif b.get('user_override') and not a.get('user_override'):
        dom = b
    world = {}
    for src in (a.get('world') or {}, b.get('world') or {}):
        for bk, w in src.items():
            cur = world.get(bk)
            if cur is None:
                world[bk] = dict(w)
                continue
            m = (cur.get('n', 0) + w.get('n', 0)) or 1
            co, wo = cur['offset'], w['offset']
            big = w if w.get('n', 0) > cur.get('n', 0) else cur
            world[bk] = {
                'offset': [(co[0] * cur.get('n', 0) + wo[0] * w.get('n', 0)) / m,
                           (co[1] * cur.get('n', 0) + wo[1] * w.get('n', 0)) / m],
                'n': m,
                'box': big.get('box'),
                'has_leader': big.get('has_leader', False),
                'orientation': big.get('orientation', 'Horizontal'),
            }
    return {
        'world': world,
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
        'user_override': bool(a.get('user_override') or
                              b.get('user_override')),
    }


def merge_rulesets(base_rules, new_rules):
    """Accumulate new_rules into base_rules, combining same-signature rules."""
    by_key = {}
    order = []
    for r in base_rules:
        k = rule_key(r)
        by_key[k] = r
        order.append(k)
    for nr in new_rules:
        k = rule_key(nr)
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


def _accumulate(doc, view, acc, examples=None):
    """Fold every IndependentTag in a view into the accumulator dict (and,
    when `examples` is a list, add one context example per tag)."""
    tags = DB.FilteredElementCollector(doc, view.Id) \
             .OfClass(DB.IndependentTag) \
             .WhereElementIsNotElementType() \
             .ToElements()
    pts = device_points(doc, view) if examples is not None else None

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
        tag_type_name = get_type_name(tag_sym)
        tag_type_id = eid_int(tag.GetTypeId())

        # learn the head offset in the element's LOCAL frame, so placement
        # follows each element's orientation rather than a global direction
        try:
            head = tag.TagHeadPosition
            wdx, wdy = head.X - pt.X, head.Y - pt.Y
            lh, lf = to_local(wdx, wdy, element_frame(el))
        except Exception:
            wdx = wdy = lh = lf = 0.0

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
            base_sig = dict(sig)
            base_sig.pop('comment', None)
            a = {'signature': base_sig, 'variants': {}, 'by_comment': {}}
            acc[key] = a
        vkey = u'{0}|{1}'.format(tag_family, tag_type_name)
        # tag type per Comment VALUE: if a comment consistently gets another
        # tag type than the family's majority, _finalize makes a rule for it
        ctext = sig.get('comment') or u''
        if ctext:
            bc = a['by_comment'].setdefault(ctext, {})
            cv = bc.get(vkey)
            if cv is None:
                cv = bc[vkey] = {'tag_family': tag_family,
                                 'tag_type_name': tag_type_name,
                                 'tag_type_id': tag_type_id, 'count': 0}
            cv['count'] += 1
        v = a['variants'].get(vkey)
        if v is None:
            v = {'tag_family': tag_family, 'tag_type_name': tag_type_name,
                 'tag_type_id': tag_type_id, 'count': 0,
                 'abs_hand_sum': 0.0, 'sign_votes': 0, 'facing_sum': 0.0,
                 'leader_count': 0, 'orientation': orientation,
                 'buckets': {}}
            a['variants'][vkey] = v
        v['count'] += 1
        # exact WORLD offset per facing direction (what the user really drew)
        bk = facing_bucket(el)
        b = v['buckets'].get(bk)
        if b is None:
            b = {'n': 0, 'sx': 0.0, 'sy': 0.0, 'leader': 0, 'orients': {},
                 'sa': 0.0, 'sc_abs': 0.0, 'c_votes': 0,
                 'box_a': [], 'box_c': []}
            v['buckets'][bk] = b
        # the TAG BOX position (not the head point): near edge from the wall
        # + centre along the wall, in the device frame. Reusable for any
        # facing because the tag's shape is accounted for (see _layout_tags).
        if not has_leader:
            box = tag_box_local(tag, view, pt, bk)
            if box is not None:
                b['box_a'].append(box[0])
                b['box_c'].append(box[1])
                if examples is not None and \
                        isinstance(el, DB.FamilyInstance) and \
                        not is_nested(el):
                    examples.append({
                        'fk': family_key(sig),
                        'flag': sig.get('system', '') or '',
                        'wall': bk != 'none',
                        'ctx': element_context(el, pt, bk, pts),
                        'box': box, 'w': W_LEARNED,
                        'src': view.UniqueId, 'el': el.UniqueId})
        b['n'] += 1
        b['sx'] += wdx
        b['sy'] += wdy
        if bk != 'none':
            # split into "into the room" (along facing) and "to the side"
            # (perpendicular): the side is voted, not averaged, so tags drawn
            # on both sides of similar devices don't cancel out
            a_comp, c_comp = _rotate(wdx, wdy, -int(bk))
            b['sa'] += a_comp
            b['sc_abs'] += abs(c_comp)
            if c_comp > 1e-9:
                b['c_votes'] += 1
            elif c_comp < -1e-9:
                b['c_votes'] -= 1
        if has_leader:
            b['leader'] += 1
        b['orients'][orientation] = b['orients'].get(orientation, 0) + 1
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
        world = {}
        for bk, b in dom.get('buckets', {}).items():
            m = b['n'] or 1
            if bk != 'none' and 'sa' in b:
                bside = 1.0 if b['c_votes'] >= 0 else -1.0
                off = list(_rotate(b['sa'] / m, bside * b['sc_abs'] / m,
                                   int(bk)))
            else:
                off = [b['sx'] / m, b['sy'] / m]
            world[bk] = {
                'box': _robust_pair(b.get('box_a', []), b.get('box_c', [])),
                'offset': off,
                'n': b['n'],
                'has_leader': b['leader'] > (m / 2.0),
                'orientation': max(b['orients'].items(),
                                   key=lambda kv: kv[1])[0]
                               if b['orients'] else 'Horizontal',
            }
        rule = {
            'world': world,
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
        # comment-specific tag types (same family/type, Comment says which)
        for ctext, cvars in a.get('by_comment', {}).items():
            cdom = max(cvars.values(), key=lambda x: x['count'])
            if cdom['tag_family'] == dom['tag_family'] and \
                    cdom['tag_type_name'] == dom['tag_type_name']:
                continue
            crule = dict(rule)
            crule['signature'] = dict(a['signature'], comment=ctext)
            crule['tag_family'] = cdom['tag_family']
            crule['tag_type_name'] = cdom['tag_type_name']
            crule['tag_type_id'] = cdom['tag_type_id']
            crule['sample_count'] = cdom['count']
            crule['alternatives'] = []
            crule['ambiguous'] = len(cvars) > 1
            crule['by_comment'] = True
            rules.append(crule)
    rules.sort(key=lambda r: r['sample_count'], reverse=True)
    return RuleSet(rules)


def learn_from_views(doc, views):
    """Learn a merged RuleSet from one or more tagged views."""
    acc = {}
    seen = set()
    examples = []
    for view in views:
        _accumulate(doc, view, acc, examples)
        for el in collect_taggable(doc, view):
            if el.Category is not None:
                seen.add(family_key(element_signature(el)))
    rs = _finalize(acc)
    tagged = set(family_key(r['signature']) for r in rs.rules)
    rs.skip_families = seen - tagged
    rs.examples = examples
    return rs


# --------------------------------------------------------------------------- #
# Learning from the user's corrections
# --------------------------------------------------------------------------- #

def learn_corrections(doc, view, ruleset):
    """Learn from a plan the user reviewed after Auto Tag / Copy Tags.

    Every tag in the view becomes a context example (replacing earlier
    examples from this view). Auto tags the user MOVED weigh W_CORRECTED,
    ones left alone W_KEPT, the user's own tags W_MANUAL. An auto tag whose
    TYPE the user changed overrides the tag type for that element signature.
    Returns a stats dict. Caller saves the rule set.
    """
    log = _load_log()
    auto = set(log.get('tags', []))
    placed = log.get('placed', {})
    pts = device_points(doc, view)
    tol = CORRECTION_MOVE_MM / 304.8
    stats = {'moved': 0, 'kept': 0, 'manual': 0, 'retyped': 0,
             'deleted': 0, 'examples': 0, 'moved_list': []}
    exs = []
    present = set()
    tags = DB.FilteredElementCollector(doc, view.Id) \
             .OfClass(DB.IndependentTag) \
             .WhereElementIsNotElementType() \
             .ToElements()
    for tag in tags:
        ids = _tagged_element_ids(tag)
        el = doc.GetElement(ids[0]) if ids else None
        if el is None or not isinstance(el, DB.FamilyInstance) or \
                is_nested(el):
            continue
        uid = tag.UniqueId
        present.add(uid)
        base = placed.get(uid)
        if uid in auto or base is not None:
            w = W_KEPT
            if base is not None:
                h = tag.TagHeadPosition
                bx, by = base.get('h', [h.X, h.Y])
                if math.hypot(h.X - bx, h.Y - by) > tol:
                    w = W_CORRECTED
                    stats['moved'] += 1
                    stats['moved_list'].append(el)
                else:
                    stats['kept'] += 1
                if base.get('type') is not None and \
                        eid_int(tag.GetTypeId()) != base['type']:
                    sym = doc.GetElement(tag.GetTypeId())
                    if sym is not None and ruleset.override_type(
                            element_signature(el), sym.Family.Name,
                            get_type_name(sym), eid_int(tag.GetTypeId())):
                        stats['retyped'] += 1
            else:
                stats['kept'] += 1
        else:
            w = W_MANUAL
            stats['manual'] += 1
        ex = make_example(tag, view, el, pts, w, view.UniqueId)
        if ex is not None:
            exs.append(ex)
    vuid = view.UniqueId
    for uid, base in placed.items():
        if base.get('view') == vuid and uid not in present and \
                doc.GetElement(uid) is None:
            stats['deleted'] += 1
    ruleset.add_examples(exs, vuid)
    stats['examples'] = len(exs)
    return stats


def learn_from_view(doc, view):
    """Learn a RuleSet from a single tagged view."""
    return learn_from_views(doc, [view])


# --------------------------------------------------------------------------- #
# Applying
# --------------------------------------------------------------------------- #

def collect_taggable(doc, view, extra_categories=None):
    """All taggable elements visible in a view.

    ELEC_BICS plus any category (by name) in extra_categories — pass the
    learned rules' categories so e.g. Ceilings tagged in the reference plan
    are tagged too.
    """
    from System.Collections.Generic import List
    cats = List[DB.BuiltInCategory](ELEC_BICS)
    mcf = DB.ElementMulticategoryFilter(cats)
    els = [e for e in DB.FilteredElementCollector(doc, view.Id)
           .WherePasses(mcf)
           .WhereElementIsNotElementType()
           .ToElements() if not is_nested(e)]
    extra = set(c for c in (extra_categories or []) if c)
    if extra:
        have = set(eid_int(e.Id) for e in els)
        for e in DB.FilteredElementCollector(doc, view.Id) \
                   .WhereElementIsNotElementType().ToElements():
            c = e.Category
            if c is None or c.Name not in extra:
                continue
            if c.CategoryType != DB.CategoryType.Model:
                continue
            if eid_int(e.Id) in have or is_nested(e):
                continue
            els.append(e)
            have.add(eid_int(e.Id))
    return els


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
            key = u'{0}|{1}'.format(fam.Name, get_type_name(sym))
            cache[key] = sym
        except Exception:
            continue
    return cache


def resolve_tag_symbol(doc, rule, cache):
    """Find the FamilySymbol for a rule's tag, by id then by name."""
    tid = rule.get('tag_type_id')
    if tid:
        e = doc.GetElement(make_eid(tid))
        # the id is only trusted when it is still the same tag family
        if isinstance(e, DB.FamilySymbol) and \
                (not rule.get('tag_family') or
                 e.Family.Name == rule.get('tag_family')):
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


def place_tags(doc, view, jobs, leader_mode=None, examples=None):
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

    jobs = [_normalize_job(j) for j in jobs]

    # legacy side pre-assignment only when no job carries learned world data
    # (it deliberately moves tags away from where the user drew them)
    if PLACE_MODE == 'oriented' and not any(
            j['world_offset'] is not None or (j['rule'] or {}).get('world')
            for j in jobs):
        legacy = _preassign_adjacent_sides(
            [(j['el'], j['symbol'], j['leader'], j['orientation'],
              j['offset']) for j in jobs], unit)
        for j, t in zip(jobs, legacy):
            j['offset'] = t[4]

    created = []
    els = []           # tagged element per created tag (parallel to created)
    init_heads = []    # the learned head position per created tag
    forced = []        # per-tag: rule said "always leader"
    movable = []       # per-tag: may be moved to resolve overlaps
    failed_els = []    # elements where IndependentTag.Create threw
    tag_rule = {}      # tag id -> rule (for the learned tag-box position)
    for job in jobs:
        el, symbol = job['el'], job['symbol']
        force_leader, orient = job['leader'], job['orientation']
        offset = job['offset']
        pt = element_point(el)
        if pt is None:
            continue
        if not symbol.IsActive:
            symbol.Activate()
            doc.Regenerate()
        learned = None
        if job['world_offset'] is not None:
            learned = (job['world_offset'], orient, force_leader, True)
        elif job['rule'] is not None:
            learned = _learned_world_head(el, job['rule'])
        if learned is not None:
            (wdx, wdy), orient, force_leader, fixed = learned
            head = DB.XYZ(pt.X + wdx, pt.Y + wdy, pt.Z)
            tag_orient = _orientation(orient)
        elif PLACE_MODE == 'oriented':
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
        if learned is None:
            fixed = False
        add_leader = bool(force_leader) if leader_mode == 'learned' \
            else leader_mode == 'always'
        try:
            tag = DB.IndependentTag.Create(
                doc, symbol.Id, view.Id, DB.Reference(el),
                add_leader, tag_orient, head)
            if add_leader:
                # Create() may shift the head when a leader is added
                tag.TagHeadPosition = head
        except Exception:
            failed_els.append(el)
            continue
        _set_marker(tag)
        created.append(tag)
        els.append(el)
        init_heads.append((head.X, head.Y))
        forced.append(bool(force_leader))
        movable.append(FLIP_LEARNED_TAGS or not fixed)
        tag_rule[eid_int(tag.Id)] = job['rule']

    doc.Regenerate()   # so tag text + bounding boxes are computed

    # drop tags that render empty / "?" (element is missing the tagged data)
    empty_elements = []
    if SKIP_EMPTY_TAGS and created:
        keep_c, keep_e, keep_h, keep_f, keep_m = [], [], [], [], []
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
                keep_m.append(movable[i])
        created, els, init_heads, forced, movable = \
            keep_c, keep_e, keep_h, keep_f, keep_m
        doc.Regenerate()

    if LAYOUT_ENABLED and created:
        _layout_tags(doc, view, created, els,
                     [tag_rule.get(eid_int(t.Id)) for t in created],
                     examples)
    elif PLACE_MODE == 'oriented' and created and any(movable):
        _flip_overlaps(doc, view, created, els, unit, movable)
    elif RELAX_ENABLED and created:
        _relax_overlaps(doc, view, created, init_heads, forced, unit,
                        leader_mode)
    return created, empty_elements, failed_els


_FLIP_PASSES = 4   # maximum flip iterations before giving up


def symbol_box(el, view):
    """The DRAWN symbol extent of a device in a view, [minX,minY,maxX,maxY].

    get_BoundingBox() of the host family is useless here: it includes the 3D
    body (up to 2 m for curtain feed points) or is much wider than the
    symbol. Measured on the user's A2 plan this model matches his manual
    tags (they stay clear of it):
      - families with nested parts (GEWISS boxes/plates): union of the
        parts' boxes = the drawn symbol stack;
      - others: the symbolic curves the view actually draws;
      - else a 130 mm square around the insertion point.
    """
    doc = el.Document
    boxes = []
    try:
        for sid in el.GetSubComponentIds():
            sb = doc.GetElement(sid).get_BoundingBox(view)
            if sb is not None:
                boxes.append(sb)
    except Exception:
        pass
    if boxes:
        return [min(b.Min.X for b in boxes), min(b.Min.Y for b in boxes),
                max(b.Max.X for b in boxes), max(b.Max.Y for b in boxes)]
    xs, ys = [], []
    try:
        opt = DB.Options()
        opt.View = view
        stack = [el.get_Geometry(opt)]
        guard = 0
        while stack and guard < 50:
            guard += 1
            ge = stack.pop()
            if ge is None:
                continue
            for go in ge:
                if isinstance(go, DB.GeometryInstance):
                    stack.append(go.GetInstanceGeometry())
                elif isinstance(go, DB.Curve):
                    # endpoints + midpoint only: tessellating some curves
                    # can hang Revit
                    for q in (go.GetEndPoint(0), go.GetEndPoint(1),
                              go.Evaluate(0.5, True)):
                        xs.append(q.X)
                        ys.append(q.Y)
    except Exception:
        pass
    if xs:
        return [min(xs), min(ys), max(xs), max(ys)]
    pt = element_point(el)
    if pt is None:
        return None
    h = 65.0 / 304.8
    return [pt.X - h, pt.Y - h, pt.X + h, pt.Y + h]


def _rect_hit(a, b, pad):
    """True if a overlaps b by more than -pad (pad < 0 tolerates overlap)."""
    return not (a[2] + pad <= b[0] or b[2] + pad <= a[0] or
                a[3] + pad <= b[1] or b[3] + pad <= a[1])


def _preferred_box(el, rule, cur_box_local, examples=None, ctx=None):
    """Where the tag box should sit: [a, c] in the device frame (near edge
    from the wall, centre along the wall), or [dx, dy] box centre for
    elements without facing. Order: the most similar context example, the
    learned per-family median, the tag's current position."""
    bk = facing_bucket(el)
    if rule is not None and examples and ctx is not None:
        p = predict_box(examples, element_signature(el), bk, ctx)
        if p is not None:
            return p
    world = (rule or {}).get('world') or {}
    w = world.get(bk)
    if w and w.get('box'):
        return list(w['box'])
    if bk != 'none':
        # box position in the device frame is orientation-independent, so
        # any learned wall direction can be reused
        cands = [(k, v) for k, v in world.items()
                 if k != 'none' and v.get('box')]
        if cands:
            return list(max(cands, key=lambda kv: kv[1].get('n', 0))[1]['box'])
    return cur_box_local


def _layout_tags(doc, view, tags, els, rules, examples=None):
    """Move each tag to its learned spot, or the nearest free spot.

    Free = not overlapping another tag (keeps _TAG_GAP_MM) and not covering
    a drawn device symbol by more than _SYMBOL_TOL_MM. Wall-device tags only
    slide ALONG the wall or further INTO the room (never toward the wall).
    Crowded spots are laid out first so clusters get their best slots.
    Tags of other elements already in the view are fixed obstacles.
    """
    mm = 1.0 / 304.8
    k = max(getattr(view, 'Scale', 25) or 25, 1) / 25.0   # steps scale with view
    gap, tol = _TAG_GAP_MM * mm * k, _SYMBOL_TOL_MM * mm * k
    moving = set(eid_int(t.Id) for t in tags)

    obst = []
    pts = []
    for e in collect_taggable(doc, view):
        if isinstance(e, DB.FamilyInstance) and \
                isinstance(e.Location, DB.LocationPoint):
            r = symbol_box(e, view)
            if r is not None:
                obst.append(r)
            p = element_point(e)
            if p is not None:
                pts.append((eid_int(e.Id), p.X, p.Y))
    placed = []
    for t in DB.FilteredElementCollector(doc, view.Id) \
               .OfClass(DB.IndependentTag).WhereElementIsNotElementType():
        if eid_int(t.Id) in moving:
            continue
        r = _tag_rect(t, view)
        if r is not None:
            placed.append(r)

    jobs = []
    for t, el, rule in zip(tags, els, rules):
        pt = element_point(el)
        rect = _tag_rect(t, view)
        if pt is None or rect is None:
            continue
        if el.Category is not None and \
                eid_int(el.Category.Id) == int(DB.BuiltInCategory.OST_Ceilings):
            placed.append(rect)          # ceiling tags stay put
            continue
        h = t.TagHeadPosition
        rel = [rect[0] - h.X, rect[1] - h.Y, rect[2] - h.X, rect[3] - h.Y]
        bk = facing_bucket(el)
        cur = [rect[0] - pt.X, rect[1] - pt.Y, rect[2] - pt.X, rect[3] - pt.Y]
        if bk != 'none':
            lc = _box_local(cur, int(bk))
            cur_pref = [lc[0], (lc[1] + lc[3]) * 0.5]
        else:
            cur_pref = [(cur[0] + cur[2]) * 0.5, (cur[1] + cur[3]) * 0.5]
        ctx = element_context(el, pt, bk, pts) if examples else None
        jobs.append([t, pt, bk, rel,
                     _preferred_box(el, rule, cur_pref, examples, ctx), 0])
    for j in jobs:
        j[5] = sum(1 for q in jobs if q[1].DistanceTo(j[1]) < 2.0 * k)
    jobs.sort(key=lambda j: -j[5])

    wall_da = [x * k for x in (0.0, 0.1, 0.2, 0.33, 0.5, 0.75, 1.0, 1.4, 1.8)]
    wall_dc = [x * k for x in (0.0, 0.15, -0.15, 0.3, -0.3, 0.5, -0.5,
                               0.75, -0.75, 1.0, -1.0, 1.4, -1.4)]
    grid = [x * 0.2 * k for x in range(-8, 9)]

    for t, pt, bk, rel, pf, _ in jobs:
        if bk != 'none':
            lrel = _box_local(rel, int(bk))
            cands = []
            for da in wall_da:
                for dc in wall_dc:
                    cands.append((pf[0] + da, pf[1] + dc))
                    cands.append((pf[0] + da, -pf[1] + dc))   # other side
        else:
            cands = [(pf[0] + dx, pf[1] + dy) for dx in grid for dy in grid]
        cands.sort(key=lambda c: (c[0] - pf[0]) ** 2 + (c[1] - pf[1]) ** 2)
        # only obstacles within reach of this tag (IronPython speed)
        R = 4.0 * k

        def _near(r, px=pt.X, py=pt.Y):
            return r[2] > px - R and r[0] < px + R and \
                r[3] > py - R and r[1] < py + R
        near_placed = [r for r in placed if _near(r)]
        near_obst = [r for r in obst if _near(r)]
        for c in cands:
            if bk != 'none':
                hx, hy = _rotate(c[0] - lrel[0],
                                 c[1] - (lrel[1] + lrel[3]) * 0.5, int(bk))
            else:
                hx = c[0] - (rel[0] + rel[2]) * 0.5
                hy = c[1] - (rel[1] + rel[3]) * 0.5
            box = [pt.X + hx + rel[0], pt.Y + hy + rel[1],
                   pt.X + hx + rel[2], pt.Y + hy + rel[3]]
            if any(_rect_hit(box, r, gap) for r in near_placed):
                continue
            if any(_rect_hit(box, r, -tol) for r in near_obst):
                continue
            try:
                t.TagHeadPosition = DB.XYZ(pt.X + hx, pt.Y + hy,
                                           t.TagHeadPosition.Z)
            except Exception:
                break
            placed.append(box)
            break
        else:
            r = _tag_rect(t, view)
            if r is not None:
                placed.append(r)
    doc.Regenerate()


def _normalize_job(job):
    """Accept a job dict or a legacy tuple
    (el, symbol, leader, orientation[, local_offset[, rule]])."""
    if isinstance(job, dict):
        d = {'rule': None, 'world_offset': None, 'leader': False,
             'orientation': 'Horizontal', 'offset': None}
        d.update(job)
        return d
    return {
        'el': job[0], 'symbol': job[1], 'leader': job[2],
        'orientation': job[3],
        'offset': job[4] if len(job) > 4 else None,
        'rule': job[5] if len(job) > 5 else None,
        'world_offset': None,
    }


def _learned_world_head(el, rule):
    """((dx, dy), orientation, leader, exact) from a rule's world offsets.

    Same facing direction as learned -> the exact drawn offset (exact=True).
    Other direction -> the most-sampled direction's offset rotated by the
    angle between them (exact=False, may be flipped on overlap).
    Returns None when the rule has no world data (old rules file).
    """
    if el.Category is not None and \
            eid_int(el.Category.Id) == int(DB.BuiltInCategory.OST_Ceilings):
        # ceiling tag goes on a point inside the ceiling outline
        return ((0.0, 0.0), 'Horizontal', False, True)
    world = rule.get('world') or {}
    if not world:
        return None
    bk = facing_bucket(el)
    w = world.get(bk)
    if w is not None:
        return (tuple(w['offset']), w.get('orientation', 'Horizontal'),
                w.get('has_leader', False), True)
    numeric = [(k, v) for k, v in world.items() if k != 'none']
    if bk == 'none' or not numeric:
        return None
    src_k, w = max(numeric, key=lambda kv: kv[1].get('n', 0))
    dx, dy = _rotate(w['offset'][0], w['offset'][1], int(bk) - int(src_k))
    return ((dx, dy), w.get('orientation', 'Horizontal'),
            w.get('has_leader', False), False)


def _flip_overlaps(doc, view, tags, els, unit, movable=None):
    """Move overlapping tags to the OTHER side of their symbol, up to
    _FLIP_PASSES rounds so that a flip which uncovers a new overlap can be
    resolved in the next pass. Tags with movable[i] False stay put (they are
    exactly where the reference plan had them) but still act as obstacles."""
    n = len(tags)
    if movable is None:
        movable = [True] * n
    pad = _PAD_MULT * unit
    rects = [_tag_rect(t, view) for t in tags]

    for _ in range(_FLIP_PASSES):
        changed = False
        for i in range(n):
            if rects[i] is None or not movable[i]:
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


# --------------------------------------------------------------------------- #
# Copy tags from a reference view (same apartment type, same orientation)
# --------------------------------------------------------------------------- #

def source_tag_groups(doc, src_view):
    """Every tagged element in the reference view with all of its tags.

    Returns a list of dicts: base / fam keys, XY point, facing bucket, and
    'tags' = [{symbol_id, offset (world dx,dy), orientation, leader}].
    """
    groups = {}
    tags = DB.FilteredElementCollector(doc, src_view.Id) \
             .OfClass(DB.IndependentTag) \
             .WhereElementIsNotElementType() \
             .ToElements()
    for tag in tags:
        ids = _tagged_element_ids(tag)
        if not ids:
            continue
        el = doc.GetElement(ids[0])
        if el is None:
            continue
        pt = element_point(el)
        if pt is None:
            continue
        g = groups.get(eid_int(el.Id))
        if g is None:
            sig = element_signature(el)
            g = {'base': sig_key(sig, False), 'fam': family_key(sig),
                 'xy': (pt.X, pt.Y), 'bucket': facing_bucket(el),
                 'tags': [], 'used': False}
            groups[eid_int(el.Id)] = g
        try:
            head = tag.TagHeadPosition
            off = (head.X - pt.X, head.Y - pt.Y)
        except Exception:
            off = (0.0, 0.0)
        try:
            orient = str(tag.TagOrientation)
        except Exception:
            orient = 'Horizontal'
        try:
            leader = bool(tag.HasLeader)
        except Exception:
            leader = False
        g['tags'].append({'symbol_id': tag.GetTypeId(), 'offset': off,
                          'orientation': orient, 'leader': leader})
    return list(groups.values())


def _estimate_translation(src_groups, dst_items, grid=0.25):
    """Most common XY shift between same-type elements of the two views.

    Every (source, target) pair of the same family/type votes for its shift;
    the true shift between the two apartments collects one vote per real
    element pair, so it wins. Returns ((dx, dy), votes).
    """
    by_base = {}
    for g in src_groups:
        by_base.setdefault(g['base'], []).append(g['xy'])
    votes = {}
    sums = {}
    for d in dst_items:
        for sx, sy in by_base.get(d['base'], []):
            dx, dy = d['xy'][0] - sx, d['xy'][1] - sy
            k = (int(round(dx / grid)), int(round(dy / grid)))
            votes[k] = votes.get(k, 0) + 1
            s = sums.setdefault(k, [0.0, 0.0])
            s[0] += dx
            s[1] += dy
    if not votes:
        return (0.0, 0.0), 0
    k = max(votes, key=lambda kk: votes[kk])
    n = votes[k]
    return (sums[k][0] / n, sums[k][1] / n), n


def build_transfer_jobs(doc, src_view, dst_elements, skip_ids=None,
                        tol=None):
    """Match target elements to reference-view elements and copy their tags.

    Returns (jobs, matched_els, unmatched_els, translation, votes).
    jobs are dicts ready for place_tags with the exact source tag type,
    world offset, orientation and leader.
    """
    tol = TRANSFER_TOL if tol is None else tol
    skip_ids = skip_ids or set()
    src = source_tag_groups(doc, src_view)
    dst = []
    for el in dst_elements:
        if eid_int(el.Id) in skip_ids:
            continue
        pt = element_point(el)
        if pt is None:
            continue
        sig = element_signature(el)
        dst.append({'el': el, 'base': sig_key(sig, False),
                    'fam': family_key(sig), 'xy': (pt.X, pt.Y),
                    'bucket': facing_bucket(el)})

    (tx, ty), votes = _estimate_translation(src, dst)

    # candidate pairs: same family+type first, then same family; same facing
    pairs = []
    for di, d in enumerate(dst):
        px, py = d['xy'][0] - tx, d['xy'][1] - ty
        for si, g in enumerate(src):
            if g['bucket'] != d['bucket']:
                continue
            if g['base'] == d['base']:
                rank = 0
            elif g['fam'] == d['fam']:
                rank = 1
            else:
                continue
            dist = math.hypot(g['xy'][0] - px, g['xy'][1] - py)
            if dist <= tol:
                pairs.append((rank, dist, di, si))
    pairs.sort()

    used_d, used_s = set(), set()
    jobs, matched = [], []
    for rank, dist, di, si in pairs:
        if di in used_d or si in used_s:
            continue
        used_d.add(di)
        used_s.add(si)
        el = dst[di]['el']
        matched.append(el)
        for t in src[si]['tags']:
            sym = doc.GetElement(t['symbol_id'])
            if not isinstance(sym, DB.FamilySymbol):
                continue
            jobs.append({'el': el, 'symbol': sym,
                         'world_offset': t['offset'],
                         'orientation': t['orientation'],
                         'leader': t['leader']})
    unmatched = [d['el'] for i, d in enumerate(dst) if i not in used_d]
    return jobs, matched, unmatched, (tx, ty), votes


def _set_marker(tag):
    try:
        p = tag.get_Parameter(DB.BuiltInParameter.ALL_MODEL_INSTANCE_COMMENTS)
        if p is not None and not p.IsReadOnly:
            p.Set(MARKER)
    except Exception:
        pass


# Tag families usually have NO Comments parameter, so the marker above is
# often impossible to write. Every created tag's UniqueId is therefore also
# recorded in a per-project file, which Clear My Tags reads.

def _created_log_path():
    from pyrevit import script
    return script.get_document_data_file(file_id='vdc_autotags',
                                         file_ext='json')


def _load_log():
    """{'tags': [uid...], 'placed': {uid: {'h': [x, y], 'type': id,
    'view': view uid}}} - 'placed' is where the tool left each tag, so Learn
    Corrections can tell which tags the user moved or retyped."""
    import os.path as op
    path = _created_log_path()
    if not op.isfile(path):
        return {}
    try:
        with open(path, 'r') as f:
            return json.load(f) or {}
    except Exception:
        return {}


def _load_created():
    return set(_load_log().get('tags', []))


def record_created(tags):
    """Remember tags this tool placed, and where (call after the transaction
    commits, so the positions are final)."""
    log = _load_log()
    uids = set(log.get('tags', []))
    placed = log.get('placed', {})
    for t in tags:
        try:
            uid = t.UniqueId
            uids.add(uid)
            h = t.TagHeadPosition
            placed[uid] = {'h': [h.X, h.Y], 'type': eid_int(t.GetTypeId()),
                           'view': t.Document.GetElement(t.OwnerViewId)
                                    .UniqueId}
        except Exception:
            pass
    try:
        with open(_created_log_path(), 'w') as f:
            json.dump({'tags': sorted(uids), 'placed': placed}, f)
    except Exception:
        pass


def is_marked(tag, created_uids=None):
    try:
        p = tag.get_Parameter(DB.BuiltInParameter.ALL_MODEL_INSTANCE_COMMENTS)
        if p is not None and p.AsString() == MARKER:
            return True
    except Exception:
        pass
    if created_uids is None:
        created_uids = _load_created()
    try:
        return tag.UniqueId in created_uids
    except Exception:
        return False


def marked_tags(doc, view):
    """Every tag in the view that this tool placed."""
    out = []
    created_uids = _load_created()
    tags = DB.FilteredElementCollector(doc, view.Id) \
             .OfClass(DB.IndependentTag) \
             .WhereElementIsNotElementType() \
             .ToElements()
    for tag in tags:
        if is_marked(tag, created_uids):
            out.append(tag)
    return out
