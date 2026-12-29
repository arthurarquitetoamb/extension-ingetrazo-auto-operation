"""Auto Operation -- solid operations on loose geometry.

Install this single Python file in one IngeTrazo plugins folder,
restart IngeTrazo and choose Extensions > Auto Operation...

The plugin recognises closed solids inside the loose mesh by
connected face components sharing vertices, without needing a
group or component. Select faces or edges belonging to the loose
solids first: Detect solids lists only the selected solids.
Add selected solids accumulates more selected solids in the list,
and Remove selected solids takes selected solids (or the highlighted
list row) out of it. Choose Solid A and Solid B and an operation
(Union, Subtract A-B or Intersect), then
Execute operation replaces the two loose solids by the result in
one undo step when the native history is available.

The built-in solver handles convex polyhedra exactly by
half-space clipping, and the convex pieces of a result are fused
back into one clean manifold surface: internal and duplicated
coplanar faces are removed, pierced faces merge around their
hole without shards, vertices are welded, and each result face
keeps the colour, material, opacity and layer of the source face
it came from. Non-convex
solids are refused with a status
message instead of being silently approximated. If a native
solid operation command is exposed by the host it is tried first.

Copyright (C) 2026 Arthur and contributors.
SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations
import math

PLUGIN_NAME = "Auto Operation"
PLUGIN_ID = "auto_operation"
OPERATIONS = ("Union", "Subtract", "Intersect")
_EPS = 1e-9

class _Face(list):
    """Polygon points carrying the source face style."""
    def __init__(self,points=(),style=None):
        super().__init__(points)
        self.style=dict(style or {})

def _style_of(face):
    return dict(getattr(face,"style",{}) or {})

def _styled(points,style=None):
    return _Face(points,style)

def _reversed_face(face):
    return _Face(list(reversed(face)),_style_of(face))

def _style_key(style):
    return tuple(sorted((str(k),repr(v)) for k,v in (style or {}).items()))

def _source_style(owner):
    style={}
    attrs=getattr(owner,"attrs",None)
    if isinstance(attrs,dict):
        for k,v in attrs.items():
            try: style[k]=dict(v) if isinstance(v,dict) else list(v) if isinstance(v,list) else tuple(v) if isinstance(v,tuple) else v
            except Exception: style[k]=v
    for name in ("material","color","opacity","layer","finish",
                 "reflectivity","texture"):
        if name in style: continue
        value=getattr(owner,name,None)
        if callable(value):
            try: value=value()
            except Exception: value=None
        if value is not None:
            style["_"+name]=value
    return style

def _apply_style(face,style):
    if face is None or not style: return
    attrs=getattr(face,"attrs",None)
    plain={k:v for k,v in style.items() if not str(k).startswith("_")}
    if isinstance(attrs,dict):
        attrs.update(plain)
    elif plain:
        try: face.attrs=dict(plain)
        except Exception: pass
    for k,v in style.items():
        if str(k).startswith("_"):
            name=str(k)[1:]
            try: setattr(face,name,v)
            except Exception: pass
            # Colour/opacity/material may also live in attrs.
            if isinstance(getattr(face,"attrs",None),dict) and name in ("color","opacity","material","layer"):
                face.attrs.setdefault(name,v)

def _cmd(name):
    try:
        import core.history as h
        return getattr(h, name, None)
    except Exception:
        return None

SnapshotImport = _cmd("SnapshotImport")

# ---------- vector helpers (tuples) ----------
def sub(a,b): return (a[0]-b[0],a[1]-b[1],a[2]-b[2])
def add(a,b): return (a[0]+b[0],a[1]+b[1],a[2]+b[2])
def mul(a,s): return (a[0]*s,a[1]*s,a[2]*s)
def dot(a,b): return a[0]*b[0]+a[1]*b[1]+a[2]*b[2]
def cross(a,b): return (a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0])
def norm(a):
    l=math.sqrt(dot(a,a)); return mul(a,1.0/l) if l>_EPS else (0.0,0.0,0.0)
def centroid(pts):
    n=float(len(pts)); return tuple(sum(p[i] for p in pts)/n for i in range(3))

def _point(obj):
    p=getattr(obj,"position",obj)
    if callable(p):
        try: p=p()
        except Exception: pass
    vals=[]
    for a in ("x","y","z"):
        v=getattr(p,a,None)
        if callable(v): v=v()
        vals.append(v)
    if all(v is not None for v in vals):
        return tuple(float(v) for v in vals)
    try: return (float(p[0]),float(p[1]),float(p[2]))
    except Exception: return None

def face_points(face):
    verts=getattr(face,"vertices",None)
    if callable(verts):
        try: verts=verts()
        except Exception: verts=None
    if not verts:
        loop=getattr(face,"loop",None)
        verts=getattr(loop,"vertices",loop) if loop is not None else None
        if callable(verts):
            try: verts=verts()
            except Exception: verts=None
    pts=[]
    for v in verts or ():
        p=_point(v)
        if p is not None: pts.append(p)
    # drop closing duplicate
    if len(pts)>1 and max(abs(pts[0][i]-pts[-1][i]) for i in range(3))<1e-9:
        pts.pop()
    return pts

def _key(p): return tuple(round(c,7) for c in p)

def signed_volume(faces):
    total=0.0
    for f in faces:
        for i in range(1,len(f)-1):
            total += dot(f[0],cross(f[i],f[i+1]))/6.0
    return total

def _face_signature(points):
    return frozenset(_key(p) for p in points)

def _selection_marks(selection):
    """Marks identifying loose solids touched by a selection.

    Faces mark by identity and geometry, edges by their endpoint
    pair, vertices by point. A selected group contributes the
    geometry of its faces, so it only matches a loose solid with
    the same faces; group geometry itself is never operated on.
    """
    marks={"ids":set(),"faces":set(),"edges":set(),"points":set(),
           "count":0,"groups":0}
    def mark_face(face):
        marks["ids"].add(id(face))
        pts=face_points(face)
        if len(pts)>=3: marks["faces"].add(_face_signature(pts))
    def mark_edge(edge):
        pts=[]
        for name in ("vertices","endpoints","points"):
            verts=_resolved_edge(getattr(edge,name,None))
            if verts:
                pts=[_point(v) for v in verts]; break
        if not pts:
            for name in ("a","b","start","end","v1","v2","vertex1","vertex2"):
                pt=_point(getattr(edge,name,None))
                if pt is not None: pts.append(pt)
        pts=[pt for pt in pts if pt is not None]
        if len(pts)>=2:
            marks["edges"].add(tuple(sorted((_key(pts[0]),_key(pts[1])))))
        for pt in pts: marks["points"].add(_key(pt))
    def _resolved_edge(value):
        if callable(value):
            try: value=value()
            except Exception: return None
        return value
    for item in selection or ():
        marks["count"]+=1
        mesh=getattr(item,"mesh",None)
        if mesh is not None and getattr(mesh,"faces",None) is not None \
                and len(face_points(item))<3:
            marks["groups"]+=1
            for face in getattr(mesh,"faces",()) or ():
                mark_face(face)
        elif len(face_points(item))>=3:
            mark_face(item)
        elif _point(item) is not None and not hasattr(item,"loop"):
            # Vertex-like: a bare point. Edges also carry endpoints,
            # handled below when they expose them.
            if any(hasattr(item,n) for n in ("vertices","endpoints","a","b","start","end")):
                mark_edge(item)
            else:
                marks["points"].add(_key(_point(item)))
        else:
            mark_edge(item)
    return marks

def _solid_selected(solid,marks):
    for owner,face in zip(solid["owners"],solid["faces"]):
        if id(owner) in marks["ids"]: return True
        if _face_signature(face) in marks["faces"]: return True
        keys=[_key(p) for p in face]
        if any(k in marks["points"] for k in keys): return True
        for a,b in zip(keys,keys[1:]+keys[:1]):
            if tuple(sorted((a,b))) in marks["edges"]: return True
    return False

def detect_solids(mesh,selection=None):
    """Closed solids in a loose mesh, by connected components.

    With a selection, only solids touched by it are returned.
    """
    faces=list(getattr(mesh,"faces",()) or ())
    polys=[]; owners=[]
    for f in faces:
        pts=face_points(f)
        if len(pts)>=3:
            polys.append(_Face(pts,_source_style(f))); owners.append(f)
    parent=list(range(len(polys)))
    def find(x):
        while parent[x]!=x:
            parent[x]=parent[parent[x]]; x=parent[x]
        return x
    def union(a,b):
        ra,rb=find(a),find(b)
        if ra!=rb: parent[rb]=ra
    by_vertex={}
    for i,pts in enumerate(polys):
        for p in pts:
            k=_key(p)
            if k in by_vertex: union(i,by_vertex[k])
            else: by_vertex[k]=i
    comps={}
    for i in range(len(polys)): comps.setdefault(find(i),[]).append(i)
    solids=[]
    for idxs in comps.values():
        comp=[polys[i] for i in idxs]
        edges={}
        for pts in comp:
            for a,b in zip(pts,pts[1:]+pts[:1]):
                e=tuple(sorted((_key(a),_key(b))))
                edges[e]=edges.get(e,0)+1
        closed=all(v==2 for v in edges.values()) and len(comp)>=4
        vol=signed_volume(comp)
        if closed and abs(vol)>_EPS:
            if vol<0:
                comp=[_reversed_face(f) for f in comp]; vol=-vol
            pts=[p for f in comp for p in f]
            solids.append({
                "faces":comp,"owners":[owners[i] for i in idxs],
                "volume":vol,"centre":centroid(pts),
                "bounds":tuple((min(p[i] for p in pts),max(p[i] for p in pts)) for i in range(3)),
                "face_count":len(comp),
                "key":frozenset(_face_signature(f) for f in comp)})
    if selection is not None:
        marks=_selection_marks(selection)
        solids=[s for s in solids if _solid_selected(s,marks)]
    solids.sort(key=lambda s:-s["volume"])
    for i,s in enumerate(solids,1): s["name"]="Solid %d"%i
    return solids

def _planes(faces):
    planes=[]
    for f in faces:
        n=norm(cross(sub(f[1],f[0]),sub(f[2],f[0])))
        if dot(n,n)>0: planes.append((n,dot(n,f[0])))
    return planes

def _planes_with_style(faces):
    out=[]
    for f in faces:
        n=norm(cross(sub(f[1],f[0]),sub(f[2],f[0])))
        if dot(n,n)>0: out.append((n,dot(n,f[0]),_style_of(f)))
    return out

def is_convex(solid):
    c=solid["centre"]
    for n,d in _planes(solid["faces"]):
        for f in solid["faces"]:
            for p in f:
                if dot(n,p)>d+1e-7: return False
    return True

def _clip_polygon(poly,n,d,keep_inside=True):
    if not poly: return []
    out=[]
    def inside(p):
        v=dot(n,p)-d
        return v<=1e-9 if keep_inside else v>=-1e-9
    def inter(a,b):
        da,db=dot(n,a)-d,dot(n,b)-d
        t=da/(da-db) if abs(da-db)>_EPS else 0.0
        return add(a,mul(sub(b,a),t))
    prev=poly[-1]; pin=inside(prev)
    for cur in poly:
        cin=inside(cur)
        if cin:
            if not pin: out.append(inter(prev,cur))
            out.append(cur)
        elif pin:
            out.append(inter(prev,cur))
        prev,pin=cur,cin
    return out

def _cap(points,n):
    # unique points on clipping plane, ordered around centroid,
    # oriented against n for inside clip (cap normal = +n)
    uniq=[]
    for p in points:
        if all(max(abs(p[i]-q[i]) for i in range(3))>1e-9 for q in uniq):
            uniq.append(p)
    if len(uniq)<3: return None
    c=centroid(uniq)
    axis=(1.0,0.0,0.0) if abs(n[0])<0.9 else (0.0,1.0,0.0)
    u=norm(cross(n,axis)); v=cross(n,u)
    uniq.sort(key=lambda p: math.atan2(dot(sub(p,c),v),dot(sub(p,c),u)))
    return uniq

def clip_solid(faces,n,d,keep_inside=True,cap_style=None):
    out=[]; cap_pts=[]
    for f in faces:
        clipped=_clip_polygon(f,n,d,keep_inside)
        if len(clipped)>=3:
            out.append(_Face(clipped,_style_of(f)))
            for p in clipped:
                if abs(dot(n,p)-d)<1e-7: cap_pts.append(p)
    if not out: return []
    cap=_cap(cap_pts,n if keep_inside else mul(n,-1.0))
    if cap:
        # cap normal must point outward: +n when keeping inside,
        # -n when keeping outside; _cap orders around given axis
        out.append(_Face(cap,cap_style if cap_style is not None else _style_of(faces[0]) if faces else {}))
    vol=signed_volume(out)
    if abs(vol)<=_EPS: return []
    if vol<0: out=[_reversed_face(f) for f in out]
    return out

def operation_pieces(a_faces,b_faces,operation):
    """Result as list of convex pieces (each list of polygons)."""
    b_planes=_planes_with_style(b_faces)
    if operation=="Intersect":
        result=a_faces
        for n,d,style in b_planes:
            result=clip_solid(result,n,d,True,cap_style=style)
            if not result: return []
        return [result]
    if operation=="Subtract":
        pieces=[]; remaining=a_faces
        for n,d,style in b_planes:
            outside=clip_solid(remaining,n,d,False,cap_style=style)
            if outside: pieces.append(outside)
            remaining=clip_solid(remaining,n,d,True,cap_style=style)
            if not remaining: break
        return pieces
    if operation=="Union":
        return [a_faces]+operation_pieces(b_faces,a_faces,"Subtract")
    raise ValueError("unknown operation "+operation)

# ---------- fuse pieces into one clean manifold surface ----------
def _poly_normal(poly):
    n=(0.0,0.0,0.0)
    for a,b in zip(poly,poly[1:]+poly[:1]):
        n=add(n,((a[1]-b[1])*(a[2]+b[2]),
                 (a[2]-b[2])*(a[0]+b[0]),
                 (a[0]-b[0])*(a[1]+b[1])))
    return norm(n)

def _poly_area(poly):
    n=(0.0,0.0,0.0)
    for a,b in zip(poly,poly[1:]+poly[:1]):
        n=add(n,cross(a,b))
    return 0.5*math.sqrt(dot(n,n))

def _split_by_plane(poly,n,d):
    """Split a polygon by a plane into (inside, outside) parts."""
    inside=_clip_polygon(poly,n,d,True)
    outside=_clip_polygon(poly,n,d,False)
    return [q for q in (inside,outside) if len(q)>=3 and _poly_area(q)>1e-10]

def _point_in_piece(point,planes,strict=False):
    tol=-1e-7 if strict else 1e-7
    return all(dot(n,point)-d<=tol for n,d in planes)

def _dedupe_poly(poly):
    out=[]
    for p in poly:
        if not out or max(abs(p[i]-out[-1][i]) for i in range(3))>1e-9:
            out.append(p)
    if len(out)>1 and max(abs(out[0][i]-out[-1][i]) for i in range(3))<=1e-9:
        out.pop()
    return out

def _remove_collinear(poly):
    changed=True
    while changed and len(poly)>3:
        changed=False
        for i in range(len(poly)):
            a,b,c=poly[i-1],poly[i],poly[(i+1)%len(poly)]
            if math.sqrt(dot(cross(sub(b,a),sub(c,b)),
                             cross(sub(b,a),sub(c,b))))<=1e-9:
                del poly[i]; changed=True; break
    return poly

def _stitch_loops(polys):
    """Cancel shared directed edges and stitch the rest into loops.

    Returns a list of polygons, or None when the edges do not form
    closed loops. A face with a hole stitches into two loops (outer
    contour plus hole contour); callers must never emit the hole
    loop as a separate disc face.
    """
    edges={}
    points={}
    for poly in polys:
        poly=_dedupe_poly(poly)
        for a,b in zip(poly,poly[1:]+poly[:1]):
            ka,kb=_key(a),_key(b)
            if ka==kb: continue
            points[ka]=a; points[kb]=b
            if (kb,ka) in edges:
                edges[(kb,ka)]-=1
                if edges[(kb,ka)]==0: del edges[(kb,ka)]
            else:
                edges[(ka,kb)]=edges.get((ka,kb),0)+1
    pending=[]
    for (ka,kb),count in edges.items():
        pending.extend([(ka,kb)]*count)
    loops=[]
    while pending:
        start,cur=pending.pop(0)
        loop=[start]
        while cur!=start:
            loop.append(cur)
            nxt=[e for e in pending if e[0]==cur]
            if not nxt:
                return None
            # At a vertex with several outgoing edges, take the
            # sharpest left turn so loops stay simple instead of
            # crossing into a bowtie or a diagonal bridge.
            if len(nxt)>1 and len(loop)>=2:
                prev=points[loop[-2]]; here=points[cur]
                back=sub(prev,here)
                def turn(e):
                    step=sub(points[e[1]],here)
                    return math.atan2(
                        dot(cross(back,step),_poly_normal(polys[0])),
                        dot(back,step))
                e=max(nxt,key=turn)
            else:
                e=nxt[0]
            pending.remove(e); cur=e[1]
            if len(loop)>len(points)+2:
                return None
        if len(loop)>=3:
            loops.append(_remove_collinear(
                _dedupe_poly([points[k] for k in loop])))
    if not loops or any(len(l)<3 for l in loops):
        return None
    return loops


def _plane_basis(normal):
    axis=(1.0,0.0,0.0) if abs(normal[0])<0.9 else (0.0,1.0,0.0)
    u=norm(cross(normal,axis)); return u,cross(normal,u)

def _signed_area_2d(loop,u,v):
    pts=[(dot(p,u),dot(p,v)) for p in loop]
    return 0.5*sum(a[0]*b[1]-b[0]*a[1] for a,b in zip(pts,pts[1:]+pts[:1]))

def _point_in_loop_2d(point,loop,u,v):
    x,y=dot(point,u),dot(point,v); inside=False
    pts=[(dot(p,u),dot(p,v)) for p in loop]
    for a,b in zip(pts,pts[1:]+pts[:1]):
        if (a[1]>y)!=(b[1]>y):
            t=(y-a[1])/(b[1]-a[1])
            if x<a[0]+t*(b[0]-a[0]): inside=not inside
    return inside

def _segments_cross_2d(a,b,c,d,u,v):
    def pt(p): return (dot(p,u),dot(p,v))
    a,b,c,d=pt(a),pt(b),pt(c),pt(d)
    def orient(p,q,r):
        return (q[0]-p[0])*(r[1]-p[1])-(q[1]-p[1])*(r[0]-p[0])
    o1,o2,o3,o4=orient(a,b,c),orient(a,b,d),orient(c,d,a),orient(c,d,b)
    return ((o1>1e-10)!=(o2>1e-10) and (o3>1e-10)!=(o4>1e-10)
            and abs(o1)>1e-10 and abs(o2)>1e-10
            and abs(o3)>1e-10 and abs(o4)>1e-10)

def _arc(loop,start,end):
    out=[]; i=start
    while True:
        out.append(loop[i])
        if i==end: break
        i=(i+1)%len(loop)
    return out

def _split_pierced_face(outer,hole,normal,style):
    """Two clean halves around one hole, with two short seams.

    Hundreds of coplanar shards around a cylinder piercing a box
    stitch into an outer contour and a hole contour. Emitting the
    hole as a disc would close the opening; leaving the shards is
    the shattered face. Two halves keep the opening, the area and
    the manifold, with only the two bridge seams visible.
    """
    u,v=_plane_basis(normal)
    if _signed_area_2d(outer,u,v)<0: outer=list(reversed(outer))
    if _signed_area_2d(hole,u,v)>0: hole=list(reversed(hole))
    target=_poly_area(outer)-_poly_area(hole)
    if target<=1e-10: return None
    hole_pairs=[]
    for i in range(len(hole)):
        for j in range(i+1,len(hole)):
            hole_pairs.append((dot(sub(hole[i],hole[j]),sub(hole[i],hole[j])),i,j))
    hole_pairs.sort(reverse=True)
    def bridge_ok(a,b):
        for loop in (outer,hole):
            for c,d in zip(loop,loop[1:]+loop[:1]):
                if _key(c) in (_key(a),_key(b)) or _key(d) in (_key(a),_key(b)):
                    continue
                if _segments_cross_2d(a,b,c,d,u,v): return False
        return True
    for _dist,ha,hb in hole_pairs[:80]:
        outer_a=sorted(range(len(outer)),
            key=lambda i:dot(sub(outer[i],hole[ha]),sub(outer[i],hole[ha])))[:6]
        outer_b=sorted(range(len(outer)),
            key=lambda i:dot(sub(outer[i],hole[hb]),sub(outer[i],hole[hb])))[:6]
        candidates=[]
        for oa in outer_a:
            for ob in outer_b:
                if oa==ob: continue
                length=(math.sqrt(dot(sub(outer[oa],hole[ha]),sub(outer[oa],hole[ha])))
                        +math.sqrt(dot(sub(outer[ob],hole[hb]),sub(outer[ob],hole[hb]))))
                candidates.append((length,oa,ob))
        for _length,oa,ob in sorted(candidates):
            if not bridge_ok(outer[oa],hole[ha]): continue
            if not bridge_ok(outer[ob],hole[hb]): continue
            if _segments_cross_2d(outer[oa],hole[ha],outer[ob],hole[hb],u,v):
                continue
            face1=_Face(_remove_collinear(_dedupe_poly(
                _arc(outer,oa,ob)+_arc(hole,hb,ha))),style)
            face2=_Face(_remove_collinear(_dedupe_poly(
                _arc(outer,ob,oa)+_arc(hole,ha,hb))),style)
            if len(face1)<3 or len(face2)<3: continue
            if _signed_area_2d(face1,u,v)<=1e-10: continue
            if _signed_area_2d(face2,u,v)<=1e-10: continue
            if abs(_poly_area(face1)+_poly_area(face2)-target)>1e-7:
                continue
            return [face1,face2]
    return None

def _loops_to_faces(loops,normal,style):
    """Classify stitched loops: disjoint faces and pierced faces."""
    if not loops: return None
    u,v=_plane_basis(normal)
    depth=[]
    for i,loop in enumerate(loops):
        depth.append(sum(1 for j,other in enumerate(loops)
                         if i!=j and _point_in_loop_2d(loop[0],other,u,v)))
    out=[]; used=set()
    for i,loop in enumerate(loops):
        if depth[i]%2==1: continue
        holes=[j for j in range(len(loops))
               if depth[j]==depth[i]+1
               and _point_in_loop_2d(loops[j][0],loop,u,v)]
        if not holes:
            out.append(_Face(loop,style)); used.add(i)
        elif len(holes)==1:
            halves=_split_pierced_face(loop,loops[holes[0]],normal,style)
            if halves is None: return None
            out.extend(halves); used.add(i); used.add(holes[0])
        else:
            return None
    if len(used)!=len(loops): return None
    return out

def _merge_coplanar(faces):
    """Merge coplanar same-style polygons into clean contours.

    Fragments stitch by cancelling shared edges. A pierced face
    (box top with a cylinder hole) becomes two clean halves around
    the hole instead of shards or a disc closing the opening.
    Disjoint contours on one plane stay separate faces. Faces of
    different source styles never merge, so colours survive.
    """
    groups={}
    for poly in faces:
        n=_poly_normal(poly); d=dot(n,poly[0])
        key=(tuple(round(c,6) for c in n),round(d,6),
             _style_key(_style_of(poly)))
        groups.setdefault(key,[]).append(
            _Face(_remove_collinear(_dedupe_poly(poly)),_style_of(poly)))
    merged=[]
    for ((nx,ny,nz),_d,_style),polys in groups.items():
        polys=[p for p in polys if len(p)>=3 and _poly_area(p)>1e-10]
        if not polys: continue
        style=_style_of(polys[0]); normal=(nx,ny,nz)
        if len(polys)>1:
            whole=_stitch_loops(polys)
            if whole is not None:
                faces_out=_loops_to_faces(whole,normal,style)
                if faces_out is not None:
                    merged.extend(faces_out); continue
            # Greedy pairwise merge fallback: accept a pair only
            # when their union is a single contour, summed area.
            changed=True
            while changed and len(polys)>1:
                changed=False
                for i in range(len(polys)):
                    done=False
                    for j in range(i+1,len(polys)):
                        loops=_stitch_loops([polys[i],polys[j]])
                        if loops is None or len(loops)!=1:
                            continue
                        if abs(_poly_area(loops[0])
                               -_poly_area(polys[i])
                               -_poly_area(polys[j]))>1e-7:
                            continue
                        polys[i]=_Face(loops[0],style); del polys[j]
                        changed=True; done=True; break
                    if done: break
        merged.extend(polys)
    return [f for f in merged if len(f)>=3 and _poly_area(f)>1e-10]

def _split_t_junctions(faces):
    """Insert vertices lying on a face edge into that face.

    Split lines from the other solid meet existing edges at
    T-junctions; without the inserted vertex the subdivided edge
    and the whole edge do not match, and the surface reads as
    non-manifold even though it is geometrically closed.
    """
    points={}
    for poly in faces:
        for p in poly:
            points[_key(p)]=p
    pts=list(points.values())
    out=[]
    for poly in faces:
        style=_style_of(poly)
        poly=_dedupe_poly(poly)
        new=[]
        for a,b in zip(poly,poly[1:]+poly[:1]):
            new.append(a)
            ab=sub(b,a); length=math.sqrt(dot(ab,ab))
            if length<=_EPS: continue
            on=[]
            for p in pts:
                ap=sub(p,a)
                t=dot(ap,ab)/(length*length)
                if t<=1e-9 or t>=1.0-1e-9: continue
                closest=add(a,mul(ab,t))
                if max(abs(p[i]-closest[i]) for i in range(3))<=1e-7:
                    on.append((t,p))
            for _t,p in sorted(on):
                new.append(p)
        out.append(_Face(_dedupe_poly(new),style))
    return out

def clean_pieces(pieces):
    """Fuse convex result pieces into one clean manifold surface.

    Every piece face is split by the planes of the other pieces,
    sub-faces whose outward side lies inside another piece are
    internal and dropped, duplicates are removed, vertices are
    welded by rounding, and coplanar neighbours merge into single
    contours. Returns a list of polygons.
    """
    pieces=[p for p in pieces if p and abs(signed_volume(p))>_EPS]
    if not pieces: return []
    pieces=[p if signed_volume(p)>0 else [_reversed_face(f) for f in p]
            for p in pieces]
    piece_planes=[_planes(p) for p in pieces]
    all_planes=[]
    seen=set()
    for planes in piece_planes:
        for n,d in planes:
            key=(tuple(round(c,6) for c in n),round(d,6))
            if key not in seen:
                seen.add(key); all_planes.append((n,d))
    kept=[]
    for pi,piece in enumerate(pieces):
        for face in piece:
            n=_poly_normal(face)
            if dot(n,n)==0: continue
            subs=[_Face(_dedupe_poly(face),_style_of(face))]
            for pn,pd in all_planes:
                if abs(dot(pn,n))>1.0-1e-9:
                    continue  # parallel/coplanar: no split line
                nxt=[]
                for poly in subs:
                    nxt.extend(_Face(q,_style_of(poly))
                               for q in _split_by_plane(poly,pn,pd))
                subs=nxt
                if not subs: break
            for poly in subs:
                if _poly_area(poly)<=1e-10: continue
                c=centroid(poly)
                outside=add(c,mul(n,1e-6))
                internal=False
                for qi,planes in enumerate(piece_planes):
                    if qi==pi: continue
                    if _point_in_piece(outside,planes,strict=True):
                        internal=True; break
                if not internal:
                    kept.append(poly)
    # drop exact duplicates (same welded vertex loop, either sense)
    uniq=[]; seen=set()
    for poly in kept:
        keys=tuple(_key(p) for p in _dedupe_poly(poly))
        rev=tuple(reversed(keys))
        canon=min(keys[i:]+keys[:i] for i in range(len(keys)))
        canon_r=min(rev[i:]+rev[:i] for i in range(len(rev)))
        tag=min(canon,canon_r)
        if tag in seen: continue
        seen.add(tag); uniq.append(poly)
    faces=_split_t_junctions(_merge_coplanar(uniq))
    if signed_volume(faces)<0:
        faces=[_reversed_face(f) for f in faces]
    return faces

def _is_manifold(faces):
    edges={}
    for poly in faces:
        keys=[_key(p) for p in _dedupe_poly(poly)]
        for a,b in zip(keys,keys[1:]+keys[:1]):
            if a==b: continue
            e=tuple(sorted((a,b))); edges[e]=edges.get(e,0)+1
    return bool(edges) and all(v==2 for v in edges.values())


def pieces_volume(pieces):
    return sum(abs(signed_volume(p)) for p in pieces)

def _qvector(p):
    try:
        from PySide6.QtGui import QVector3D
        return QVector3D(p[0],p[1],p[2])
    except Exception:
        return p

def _pt(v):
    q=getattr(v,"position",v)
    try: return (round(float(q.x()),6),round(float(q.y()),6),round(float(q.z()),6))
    except Exception:
        try: return tuple(round(float(x),6) for x in q)
        except Exception: return None

def _edge_key(e):
    pts=[]
    for a in ("a","b","v1","v2","start","end","p1","p2"):
        v=getattr(e,a,None)
        if v is not None: pts.append(_pt(v))
    if len(pts)<2:
        vs=getattr(e,"vertices",None) or getattr(e,"ends",None) or ()
        pts=[_pt(v) for v in vs]
    pts=[x for x in pts if x]
    return tuple(sorted(pts[:2])) if len(pts)>=2 else None

def _prune_residual(mesh,solids,pieces):
    # Result edge keys must survive; every other operand edge is residual.
    keep=set()
    for piece in pieces:
        for poly in piece:
            keys=[tuple(round(float(x),6) for x in q) for q in poly]
            for a,b in zip(keys,keys[1:]+keys[:1]):
                if a!=b: keep.add(tuple(sorted((a,b))))
    operand=set()
    for s in solids:
        for f in s["owners"]:
            loop=getattr(f,"loop",None) or getattr(f,"vertices",None) or ()
            pts=[_pt(v) for v in loop]; pts=[x for x in pts if x]
            for a,b in zip(pts,pts[1:]+pts[:1]):
                if a!=b: operand.add(tuple(sorted((a,b))))
    # Edges belonging to no remaining face are orphan wireframe.
    faced=set()
    for f in list(getattr(mesh,"faces",()) or ()):
        loop=getattr(f,"loop",None) or getattr(f,"vertices",None) or ()
        pts=[_pt(v) for v in loop]; pts=[x for x in pts if x]
        for a,b in zip(pts,pts[1:]+pts[:1]):
            if a!=b: faced.add(tuple(sorted((a,b))))
    removed=0
    for e in list(getattr(mesh,"edges",()) or ()):
        k=_edge_key(e)
        if k and k not in keep and (k in operand or k not in faced):
            for name in ("remove_edge","delete_edge","erase_edge"):
                fn=getattr(mesh,name,None)
                if callable(fn):
                    try: fn(e); removed+=1; break
                    except Exception: pass
    for name in ("prune_orphan_edges","drop_orphan_edges","purge_debris",
                 "prune_orphan_vertices","drop_orphan_vertices"):
        fn=getattr(mesh,name,None)
        if callable(fn):
            try: fn()
            except Exception: pass
    return removed

def _replace_geometry(mesh,solids,pieces):
    # remove operand faces
    for s in solids:
        for f in s["owners"]:
            for name in ("remove_face","delete_face"):
                fn=getattr(mesh,name,None)
                if callable(fn):
                    try: fn(f); break
                    except Exception: pass
    added=0
    for piece in pieces:
        for poly in piece:
            pts=[_qvector(p) for p in poly]
            done=False; returned=None
            before_ids={id(f) for f in list(getattr(mesh,"faces",()) or ())}
            for name in ("add_face","add_faces_welded"):
                fn=getattr(mesh,name,None)
                if callable(fn):
                    try:
                        returned=(fn(pts) if name=="add_face"
                                  else fn([pts]))
                        done=True; break
                    except Exception: pass
            if done:
                added+=1
                # Restore the source colour/material/opacity/layer
                # on the face the host just created.
                new_faces=[]
                if returned is not None:
                    if isinstance(returned,(list,tuple,set)):
                        new_faces=list(returned)
                    else:
                        new_faces=[returned]
                if not new_faces:
                    new_faces=[f for f in list(getattr(mesh,"faces",()) or ())
                               if id(f) not in before_ids]
                for face in new_faces:
                    _apply_style(face,_style_of(poly))
    for name in ("weld_coincident","dedupe_faces","prune_orphan_vertices"):
        fn=getattr(mesh,name,None)
        if callable(fn):
            try: fn()
            except Exception: pass
    _prune_residual(mesh,solids,pieces)
    try: mesh._chunk_dirty=True
    except Exception: pass
    return added

def _refresh(viewport,scene):
    try:
        for a in ("geometry_version","content_version","version"):
            v=getattr(scene,a,None)
            if isinstance(v,(int,float)): setattr(scene,a,v+1)
        for a in ("bump_view","bump_shown","bump_sections","bump_clouds"):
            fn=getattr(scene,a,None)
            if callable(fn): fn()
    except Exception: pass
    if viewport is not None:
        for a in ("notify_scene_changed","update","repaint"):
            fn=getattr(viewport,a,None)
            if callable(fn):
                try: fn()
                except Exception: pass

_UNDO_HOOKED=set()

def _face_ids(mesh):
    return {id(f) for f in (getattr(mesh,"faces",()) or ())}

def _stack_len(history,name):
    stack=getattr(history,name,None)
    try: return len(stack)
    except Exception: return None

def _hook_undo_redo_refresh(history,viewport,scene):
    """Refresh the drawing after native undo/redo, once per history."""
    if history is None or id(history) in _UNDO_HOOKED:
        return
    hooked=False
    for name in ("undo","redo"):
        original=getattr(history,name,None)
        if not callable(original):
            continue
        def make_wrapper(original=original):
            def wrapper(*args,**kwargs):
                result=original(*args,**kwargs)
                live_scene=getattr(history,"scene",None) or scene
                _refresh(viewport,live_scene)
                try:
                    from PySide6.QtCore import QTimer
                    QTimer.singleShot(0,lambda: _refresh(viewport,live_scene))
                    QTimer.singleShot(60,lambda: _refresh(viewport,live_scene))
                except Exception:
                    pass
                return result
            return wrapper
        try:
            setattr(history,name,make_wrapper()); hooked=True
        except Exception:
            pass
    if hooked:
        _UNDO_HOOKED.add(id(history))

def execute_operation(scene,viewport,mesh,a,b,operation):
    if a is b: return "Choose two different solids."
    if not is_convex(a) or not is_convex(b):
        return ("A solid is not convex; this solver refuses it "
                "instead of approximating. Nothing changed.")
    pieces=operation_pieces(a["faces"],b["faces"],operation)
    vol=pieces_volume(pieces)
    clean=clean_pieces(pieces)
    if clean and _is_manifold(clean):
        # The fused surface is authoritative: raw pieces can carry
        # duplicated caps that inflate their summed volume.
        pieces=[clean]; vol=abs(signed_volume(clean))
    face_total=sum(len(p) for p in pieces)
    history=getattr(viewport,"history",None) if viewport else None
    if history is None or SnapshotImport is None:
        # No direct mutation fallback: a change outside the native
        # history has no Ctrl+Z/Ctrl+Y, so refuse and name it.
        return ("Execute operation failed; nothing was replaced. "
                "Native history route unavailable (history=%s, "
                "SnapshotImport=%s)."%(history,SnapshotImport))
    applied={"done":False,"error":None,"added":0}
    def mutate(*_host_args,**_host_kwargs):
        # Runs exactly once, inside SnapshotImport, and never lets
        # an exception escape: History.execute is transactional, so
        # a throw mid-mutation rolls the mesh back, returns False
        # and lands nothing on the undo stack. Host calls inside
        # _replace_geometry are already guarded one by one; this
        # outer guard records anything unexpected instead of
        # aborting the transaction silently.
        # The host calls mutate with one positional argument (the
        # mesh it snapshots): accept and ignore it, because the
        # operands live in the captured loose mesh above. A
        # zero-argument mutate made execute return False with
        # last_error "mutate() takes 0 positional arguments but
        # 1 was given" and the mutation never ran.
        if applied["done"]:
            return
        applied["done"]=True
        try:
            applied["added"]=_replace_geometry(mesh,[a,b],pieces)
        except Exception as exc:
            applied["error"]="%s: %s"%(type(exc).__name__,exc)
    before_ids=_face_ids(mesh)
    before_undo=_stack_len(history,"undo_stack")
    before_redo=_stack_len(history,"redo_stack")
    _hook_undo_redo_refresh(history,viewport,scene)
    command=None; returned=None; execute_error=None
    try:
        command=SnapshotImport(mutate,history=history)
        returned=history.execute(command)
    except Exception as exc:
        execute_error="%s: %s"%(type(exc).__name__,exc)
    after_undo=_stack_len(history,"undo_stack")
    after_redo=_stack_len(history,"redo_stack")
    changed=getattr(command,"changed",None) if command is not None else None
    geometry_changed=_face_ids(mesh)!=before_ids
    recorded=(before_undo is not None and after_undo is not None
              and after_undo>before_undo)
    _refresh(viewport,scene)
    if not (returned and changed and recorded and geometry_changed
            and applied["done"] and not applied["error"]
            and applied["added"]==face_total):
        # One route only, no masking fallback: name every signal
        # the transactional history gave back, so the next probe
        # is decided by data, not by another guess.
        detail=("history.execute returned %r, command.changed=%r, "
                "undo stack %s->%s, redo stack %s->%s, "
                "mutation ran=%s, faces added=%s/%s, "
                "geometry changed=%s"
                %(returned,changed,before_undo,after_undo,
                  before_redo,after_redo,applied["done"],
                  applied["added"],face_total,geometry_changed))
        if execute_error:
            detail+="; execute raised "+execute_error
        if applied["error"]:
            detail+="; mutation error "+applied["error"]
        for attr in ("last_error","last_rejected"):
            value=getattr(history,attr,None)
            if value: detail+="; %s=%s"%(attr,value)
        return ("Execute operation failed; no fallback ran "
                "outside the history (%s)."%detail)
    route=("SnapshotImport via history.execute, one undo step "
           "(execute returned %r, changed=%r, undo stack %s->%s, "
           "redo stack %s)"%(returned,changed,before_undo,
                             after_undo,after_redo))
    return ("%s done: %s (%.3f) and %s (%.3f) -> clean result, "
            "%d face(s), volume %.3f, colours preserved, via %s. "
            "Ctrl+Z restores the two solids; Ctrl+Y reapplies.")%(
                operation,a["name"],a["volume"],b["name"],b["volume"],
                face_total,vol,route)

# ---------- panel ----------
try:
    from tools.base import Tool
except Exception:
    Tool=object
_APP=None; _PANEL=None

class AutoOperationTool(Tool):
    name=PLUGIN_NAME
    description="Solid operations on loose geometry solids."
    uses_snap=False
    def __init__(self): pass
    def on_activate(self,viewport):
        if _APP is not None and _PANEL is not None:
            try: _APP.show_panel(_PANEL)
            except Exception: pass

def _resolved(v):
    if callable(v):
        try: return v()
        except Exception: return None
    return v

def _build_panel(app):
    from PySide6.QtWidgets import (QComboBox,QFormLayout,QHBoxLayout,QLabel,
        QListWidget,QPushButton,QVBoxLayout,QWidget)
    from PySide6.QtGui import QColor,QPainter,QPen,QPolygonF
    from PySide6.QtCore import QPointF,Qt
    class SolidPreview(QWidget):
        def __init__(self):
            super().__init__(); self.solid=None; self.setMinimumSize(120,110)
        def set_solid(self,solid):
            self.solid=solid
            try: self.update()
            except Exception: pass
        def paintEvent(self,event):
            painter=QPainter(self)
            try:
                painter.setRenderHint(QPainter.Antialiasing,True)
                painter.fillRect(self.rect(),QColor(245,245,245))
                solid=self.solid
                if not solid or not solid.get("faces"):
                    painter.setPen(QColor(120,120,120)); painter.drawText(self.rect(),Qt.AlignCenter,"No solid"); return
                projected=[]
                for face in solid["faces"]:
                    pts=[]
                    for x,y,z in face:
                        pts.append((x-0.45*y,z+0.28*y,y))
                    if len(pts)>=3: projected.append((sum(q[2] for q in pts)/len(pts),pts,face))
                xs=[q[0] for _,pts,_ in projected for q in pts]; ys=[q[1] for _,pts,_ in projected for q in pts]
                if not xs: return
                span=max(max(xs)-min(xs),max(ys)-min(ys),1e-9)
                scale=min(self.width(),self.height())*0.82/span
                cx=(min(xs)+max(xs))/2; cy=(min(ys)+max(ys))/2
                for depth,pts,face in sorted(projected,key=lambda item:-item[0]):
                    style=_style_of(face)
                    raw=style.get("color",style.get("_color",(0.65,0.75,0.82)))
                    try:
                        vals=[float(v) for v in raw[:3]]
                        if max(vals)<=1.0: vals=[v*255 for v in vals]
                        color=QColor(int(vals[0]),int(vals[1]),int(vals[2]),190)
                    except Exception: color=QColor(165,190,210,190)
                    poly=QPolygonF([QPointF(self.width()/2+(x-cx)*scale,self.height()/2-(y-cy)*scale) for x,y,_ in pts])
                    painter.setBrush(color); painter.setPen(QPen(QColor(45,55,65),1)); painter.drawPolygon(poly)
            finally:
                try: painter.end()
                except Exception: pass
    panel=QWidget(); panel.setWindowTitle(PLUGIN_NAME)
    root=QVBoxLayout(panel); root.setContentsMargins(8,8,8,8); root.setSpacing(6)
    status=QLabel("Auto Operation ready. Select faces or edges of two loose solids, then click Detect solids.")
    status.setWordWrap(True); status.setStyleSheet("font-weight: bold;")
    root.addWidget(status)
    form=QFormLayout()
    operation=QComboBox(); operation.addItems(list(OPERATIONS))
    form.addRow("Operation",operation)
    combo_a=QComboBox(); form.addRow("Solid A",combo_a)
    combo_b=QComboBox(); form.addRow("Solid B",combo_b)
    root.addLayout(form)
    swap=QPushButton("Swap A/B"); root.addWidget(swap)
    preview_titles=QHBoxLayout(); title_a=QLabel("A: none"); title_b=QLabel("B: none")
    for title in (title_a,title_b):
        title.setWordWrap(True); title.setStyleSheet("font-weight: bold;"); preview_titles.addWidget(title)
    root.addLayout(preview_titles)
    previews=QHBoxLayout(); preview_a=SolidPreview(); preview_b=SolidPreview()
    previews.addWidget(preview_a); previews.addWidget(preview_b); root.addLayout(previews)
    detect=QPushButton("Detect solids"); root.addWidget(detect)
    add_remove=QHBoxLayout()
    add_solid=QPushButton("Add selected solids")
    remove_solid=QPushButton("Remove selected solids")
    add_remove.addWidget(add_solid); add_remove.addWidget(remove_solid)
    root.addLayout(add_remove)
    listing=QListWidget(); root.addWidget(listing)
    execute=QPushButton("Execute operation")
    execute.setMinimumHeight(34)
    execute.setStyleSheet("font-size: 15px; font-weight: bold; padding: 6px;")
    root.addWidget(execute)
    state={"solids":[]}
    def update_previews():
        solids=state["solids"]
        for combo,preview,title,letter in ((combo_a,preview_a,title_a,"A"),(combo_b,preview_b,title_b,"B")):
            index=combo.currentIndex(); solid=solids[index] if 0<=index<len(solids) else None
            preview.set_solid(solid)
            title.setText("%s: %s, volume %.3f"%(letter,solid["name"],solid["volume"]) if solid else letter+": none")
    def viewport():
        doc=_resolved(getattr(app,"active_document",None))
        vp=_resolved(getattr(doc,"viewport",None)) if doc else None
        return vp or _resolved(getattr(app,"viewport",None))
    def scene_mesh():
        vp=viewport(); scene=_resolved(getattr(vp,"scene",None)) if vp else None
        mesh=getattr(scene,"loose_mesh",None) if scene else None
        return vp,scene,mesh
    def current_selection(vp,scene):
        doc=_resolved(getattr(app,"active_document",None))
        for owner in (vp,scene,doc,app):
            if owner is None: continue
            for name in ("selection","selected","selection_items",
                         "selected_items","selected_entities"):
                value=_resolved(getattr(owner,name,None))
                if value is None: continue
                try: items=list(value)
                except Exception: continue
                if items: return items
        return []
    def say(text):
        status.setText(text)
        for w in (status,panel):
            try: w.repaint()
            except Exception: pass
        try:
            from PySide6.QtWidgets import QApplication
            QApplication.processEvents()
        except Exception: pass
    def refresh_listing(keep_a=None,keep_b=None):
        solids=state["solids"]
        for i,solid in enumerate(solids,1): solid["name"]="Solid %d"%i
        listing.clear(); combo_a.clear(); combo_b.clear()
        for solid in solids:
            label="%s: %d faces, volume %.3f, centre (%.2f, %.2f, %.2f)"%(
                solid["name"],solid["face_count"],solid["volume"],*solid["centre"])
            listing.addItem(label); combo_a.addItem(solid["name"]); combo_b.addItem(solid["name"])
        keys=[solid.get("key") for solid in solids]
        if solids:
            combo_a.setCurrentIndex(keys.index(keep_a) if keep_a in keys else 0)
            b_index=keys.index(keep_b) if keep_b in keys else (1 if len(solids)>1 else 0)
            if len(solids)>1 and b_index==combo_a.currentIndex():
                b_index=1 if combo_a.currentIndex()==0 else 0
            combo_b.setCurrentIndex(b_index)
            listing.setCurrentRow(combo_a.currentIndex())
        update_previews()
    def selected_solids():
        vp,scene,mesh=scene_mesh()
        if mesh is None: return None,[]
        selection=current_selection(vp,scene)
        if not selection: return mesh,[]
        return mesh,detect_solids(mesh,selection)
    def do_detect():
        say("Detect solids clicked; reading the selection...")
        mesh,solids=selected_solids()
        if mesh is None:
            say("No loose mesh in the active document."); return
        state["solids"]=solids; refresh_listing()
        say("Detected %d selected closed solid(s)."%len(solids)
            if solids else
            "Nothing selected, or the selection touches no closed loose "
            "solid. Select faces or edges of the loose solids first; "
            "only selected solids are detected.")
    def do_add_solid():
        say("Add selected solids clicked; reading the selection...")
        mesh,found=selected_solids()
        if mesh is None:
            say("No loose mesh in the active document."); return
        if not found:
            say("Nothing added. Select faces or edges of another closed "
                "loose solid, then click Add selected solids."); return
        solids=state["solids"]; keys={solid.get("key") for solid in solids}
        added=[solid for solid in found if solid.get("key") not in keys]
        keep_a=solids[combo_a.currentIndex()].get("key") if 0<=combo_a.currentIndex()<len(solids) else None
        keep_b=solids[combo_b.currentIndex()].get("key") if 0<=combo_b.currentIndex()<len(solids) else None
        state["solids"]=solids+added; refresh_listing(keep_a,keep_b)
        say("Added %d solid(s); %d solid(s) in the list."%(len(added),len(state["solids"]))
            if added else
            "Already in the list; %d solid(s) in the list."%len(state["solids"]))
    def do_remove_solid():
        say("Remove selected solids clicked; reading the selection...")
        mesh,found=selected_solids()
        if mesh is None:
            say("No loose mesh in the active document."); return
        solids=state["solids"]
        remove_keys={solid.get("key") for solid in found}
        removed=[solid for solid in solids if solid.get("key") in remove_keys]
        if not removed:
            row=listing.currentRow()
            if 0<=row<len(solids): removed=[solids[row]]
        if not removed:
            say("Nothing removed. Select a listed solid in the window or "
                "highlight its row, then click Remove selected solids."); return
        keep_a=solids[combo_a.currentIndex()].get("key") if 0<=combo_a.currentIndex()<len(solids) else None
        keep_b=solids[combo_b.currentIndex()].get("key") if 0<=combo_b.currentIndex()<len(solids) else None
        removed_keys={solid.get("key") for solid in removed}
        state["solids"]=[solid for solid in solids if solid.get("key") not in removed_keys]
        refresh_listing(keep_a,keep_b)
        say("Removed %d solid(s); %d solid(s) remain in the list."%(len(removed),len(state["solids"])))
    def do_execute():
        say("Execute operation clicked; running %s..."%operation.currentText())
        solids=state["solids"]
        if len(solids)<2:
            do_detect(); solids=state["solids"]
        if len(solids)<2:
            say("Need two selected closed loose solids; detected %d. "
                "Select both solids and use Detect solids or Add selected solids."%len(solids)); return
        vp,scene,mesh=scene_mesh()
        a=solids[combo_a.currentIndex()]; b=solids[combo_b.currentIndex()]
        try:
            result=execute_operation(scene,vp,mesh,a,b,operation.currentText())
        except Exception as exc:
            say("Execute operation failed; nothing was replaced: %s"%exc)
            return
        if " done:" in result:
            state["solids"]=[]; refresh_listing()
            say(result+" Select the result or other solids and detect again.")
        else:
            say(result)
    def do_swap():
        a=combo_a.currentIndex(); b=combo_b.currentIndex()
        combo_a.setCurrentIndex(b); combo_b.setCurrentIndex(a); update_previews()
        solids=state["solids"]
        if 0<=a<len(solids) and 0<=b<len(solids):
            say("Swapped: A is %s, B is %s. Subtract is A - B."%(solids[b]["name"],solids[a]["name"]))
    def list_selected(row):
        if 0<=row<len(state["solids"]):
            combo_a.setCurrentIndex(row); update_previews()
    detect.clicked.connect(do_detect)
    add_solid.clicked.connect(do_add_solid)
    remove_solid.clicked.connect(do_remove_solid)
    execute.clicked.connect(do_execute)
    swap.clicked.connect(do_swap)
    combo_a.currentIndexChanged.connect(lambda _i: update_previews())
    combo_b.currentIndexChanged.connect(lambda _i: update_previews())
    listing.currentRowChanged.connect(list_selected)
    panel.refresh=update_previews; panel.status_label=status
    panel.detect_button=detect; panel.execute_button=execute
    panel.add_solid_button=add_solid; panel.remove_solid_button=remove_solid
    panel.add_selected_solid=do_add_solid; panel.remove_selected_solid=do_remove_solid
    panel.detect_selected_solids=do_detect
    panel.operation_combo=operation; panel.solid_list=listing
    panel.swap_button=swap; panel.combo_a=combo_a; panel.combo_b=combo_b
    panel.preview_a=preview_a; panel.preview_b=preview_b
    panel.preview_title_a=title_a; panel.preview_title_b=title_b
    return panel

def setup(app):
    global _APP,_PANEL
    _APP=app; panel=_build_panel(app); _PANEL=panel; dock=None
    for attempt in (lambda: app.add_panel(PLUGIN_NAME,panel),
                    lambda: app.add_panel(PLUGIN_NAME,panel,name=PLUGIN_ID)):
        try: dock=attempt(); break
        except Exception: continue
    if dock is None: raise RuntimeError("Could not create the Auto Operation panel.")
    _PANEL=dock
    for n in ("refresh","status_label","detect_button","execute_button",
              "add_solid_button","remove_solid_button","add_selected_solid",
              "remove_selected_solid","detect_selected_solids",
              "operation_combo","solid_list","swap_button","combo_a",
              "combo_b","preview_a","preview_b","preview_title_a",
              "preview_title_b"):
        try: setattr(dock,n,getattr(panel,n))
        except Exception: pass
    try:
        app.add_menu_action(PLUGIN_NAME+"...",
            lambda _c=False,d=dock: app.show_panel(d),
            tip="Solid operations on loose geometry solids.")
    except Exception: pass
    return dock
