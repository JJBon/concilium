"""Clustering and stable entity ids, in plain Python over the pair table.

Clustering is a union-find over the edges the rules (and people) make between the records of a
scope. It needs one pass over the edges, whatever the shape of the graph: a chain of 100,000
records costs what 100,000 separate pairs cost. The result does not depend on the order of the
edges.

Entity ids are assigned once and persisted. The rules, applied to each recompute:

1. **A new cluster** (none of its records had an entity) gets a new id: ``ent-`` and the first
   16 hex digits of the MD5 of its smallest record id. If that id was ever issued before (it is
   in the id registry), the MD5 of ``"<record id>|1"``, ``"|2"`` and so on, until it is free.
2. **One old id per cluster** (an entity gained records, or none): the cluster keeps it.
3. **A merge** (a cluster holds the records of several old entities): the cluster keeps the
   **oldest** id, the one issued first (the smallest sequence number in the registry). Every
   other id becomes an **alias** of it, and so do the aliases that pointed to them.
4. **A split** (an old entity's records end in several clusters): the cluster with **the most of
   its records** keeps the id; on a tie, the cluster with the smallest record id. The other
   parts get new ids by rule 1, and the registry records which id they split from.
5. An old id none of whose records is loaded any more (a batch reload without them) is
   **retired**: it is in the registry, and no lookup finds it.

Ids are never reused. Given the same history (the same records, decisions and operations, in
the same order), the ids are the same. Batch and incremental runs on the same records can give
different ids, because the first records of an incremental run get their ids before the others
arrive. They then agree **up to a renaming of entity ids**: the same records in each entity, and
the same values, lineage, conflicts, candidates and decisions. ``Engine.snapshot(canonical=True)``
compares runs that way, naming each entity after its smallest record id.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict, deque
from collections.abc import Iterable, Mapping


class UnionFind:
    def __init__(self, nodes: Iterable[str]):
        self.parent = {n: n for n in nodes}
        self.size = dict.fromkeys(self.parent, 1)

    def find(self, x: str) -> str:
        p = self.parent
        while p[x] != x:
            p[x] = p[p[x]]  # path halving
            x = p[x]
        return x

    def union(self, a: str, b: str) -> str:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return ra
        if self.size[ra] < self.size[rb]:
            ra, rb = rb, ra
        self.parent[rb] = ra
        self.size[ra] += self.size[rb]
        return ra

    def groups(self) -> list[list[str]]:
        """Each cluster as a sorted list, the clusters ordered by their smallest record id."""
        out: dict[str, list[str]] = defaultdict(list)
        for n in self.parent:
            out[self.find(n)].append(n)
        return sorted((sorted(g) for g in out.values()), key=lambda g: g[0])


def components(nodes: Iterable[str], edges: Iterable[tuple[str, str]]) -> list[list[str]]:
    uf = UnionFind(nodes)
    for a, b in edges:
        uf.union(a, b)
    return uf.groups()


PERSON = "person"  # the rule of an edge that is a person's "same"


def constrained_components(
    nodes: Iterable[str],
    edges: Iterable[tuple[str, str, str]],
    cannot: Iterable[tuple[str, str]],
) -> tuple[list[list[str]], list[tuple[str, str, str, str, str]], list[tuple[str, str]]]:
    """Clusters under **cannot-link** constraints: a person decided two records are different.

    ``edges`` are ``(a, b, rule)``; a person's "same" has the rule ``"person"``. The result
    does not depend on the order of the edges, nor on the order the records arrived in:

    1. People's "same" first, then every other edge (rules and the model alike), each step as
       below. A link a person made is settled before the links rules and models make.
    2. Records in a constraint are **anchors**. Records in none ("free" records) that no path
       of free records links to an anchor join freely: they can never put a kept-apart pair
       together. Every other free record goes to its **nearest** anchor (the fewest links,
       through free records only); one equally near two or more anchors is a unit of its own.
    3. An edge between units is **held** if it lies on some path of units between two
       records kept apart: a record linked to both sides of a "different" joins **neither**,
       and each of its links is a question for a person. Every other edge joins its units.

    Held edges are found from the block-cut tree of the unit graph: an edge is on a simple
    path between x and y if and only if its biconnected block is on the tree path between them.
    No cluster then holds a kept-apart pair, and only edges that could join one are held.

    Returns the clusters, the held edges as ``(a, b, rule, c1, c2)`` with the constraint each
    one would break (one per pair, a person's "same" before a rule; not the decided pair
    itself, which needs no new question), and every refused pair.
    """
    nodes = list(nodes)
    edges = sorted(set(edges), key=lambda e: (e[2] != PERSON, e[0], e[1], e[2]))
    cannot = sorted({(min(a, b), max(a, b)) for a, b in cannot if a != b})
    uf = UnionFind(nodes)
    held: dict[tuple[str, str], tuple[str, str, str]] = {}
    refused: set[tuple[str, str]] = set()
    for level in (True, False):  # people's "same" first
        _join_level(uf, [e for e in edges if (e[2] == PERSON) == level], cannot, held, refused)
    decided = set(cannot)
    out_held = [(*pair, *held[pair]) for pair in sorted(held) if pair not in decided]
    return uf.groups(), out_held, sorted(refused)


def _join_level(uf: UnionFind, edges, cannot, held: dict, refused: set) -> None:
    """One level of ``constrained_components``: join ``uf`` along ``edges`` except the held."""
    if not edges:
        return
    find = uf.find
    anchors = {find(x) for pair in cannot for x in pair}  # clusters holding a kept-apart record
    between = [(find(a), find(b), (a, b, rule)) for a, b, rule in edges]
    between = [(ra, rb, e) for ra, rb, e in between if ra != rb]
    adj: dict[str, set[str]] = defaultdict(set)
    for ra, rb, _ in between:
        adj[ra].add(rb)
        adj[rb].add(ra)
    # free clusters (no kept-apart record) that no path of free clusters links to an anchor
    # join freely: they can never put a kept-apart pair together
    free = UnionFind(r for r in adj if r not in anchors)
    for ra, rb, _ in between:
        if ra not in anchors and rb not in anchors:
            free.union(ra, rb)
    near_anchor = {free.find(r) for r in free.parent if adj[r] & anchors}
    for ra, rb, (a, b, _) in between:
        if ra not in anchors and rb not in anchors and free.find(ra) not in near_anchor:
            uf.union(a, b)
    # the other free clusters go to their nearest anchor (fewest links, through free clusters
    # only); one equally near two or more anchors is a unit of its own
    near: dict[str, frozenset[str]] = {x: frozenset((x,)) for x in anchors}
    frontier = sorted(anchors)
    while frontier:
        reach: dict[str, set[str]] = defaultdict(set)
        for u in frontier:
            for w in adj[u]:
                if w not in near and w not in anchors:
                    reach[w] |= near[u]
        near.update({w: frozenset(v) for w, v in reach.items()})
        frontier = sorted(reach)

    def unit(root: str) -> str:
        n = near.get(root)
        return next(iter(n)) if n is not None and len(n) == 1 else root

    links: dict[tuple[str, str], list[tuple[str, str, str]]] = defaultdict(list)
    inside: list[tuple[str, str]] = []
    for ra, rb, (a, b, rule) in between:
        if ra not in near and rb not in near:
            continue  # free, joined above
        ua, ub = unit(ra), unit(rb)
        if ua == ub:
            inside.append((a, b))
        else:
            links[(min(ua, ub), max(ua, ub))].append((a, b, rule))
    apart = {}  # unit pair kept apart -> the record pair of the constraint
    for a, b in cannot:
        ua, ub = find(a), find(b)
        apart.setdefault((min(ua, ub), max(ua, ub)), (a, b))
    marked = _on_paths(list(links), apart)
    for key, record_edges in links.items():
        conflict = marked.get(key) or apart.get(key)
        if conflict is None:
            continue
        for a, b, rule in record_edges:
            pair = (min(a, b), max(a, b))
            refused.add(pair)
            held.setdefault(pair, (rule, *conflict))
    for a, b in inside:  # a cluster joins the anchor it is nearest to
        uf.union(a, b)
    for key, record_edges in links.items():
        if key not in marked and key not in apart:
            a, b, _ = record_edges[0]
            uf.union(a, b)


def _on_paths(unit_edges, apart) -> dict[tuple[str, str], tuple[str, str]]:
    """The unit edges on some simple path between two units kept apart, each with the first
    such constraint (by record ids). Edges directly between two kept-apart units are left to
    the caller."""
    adj: dict[str, list[tuple[str, int]]] = defaultdict(list)
    edges = [e for e in unit_edges if e not in apart]
    for i, (u, v) in enumerate(edges):
        adj[u].append((v, i))
        adj[v].append((u, i))
    if not apart or not edges:
        return {}
    blocks, cut = _blocks(adj, len(edges))
    # the block-cut tree: block nodes ("b", i), cut-vertex nodes ("c", v)
    tree: dict[tuple, set[tuple]] = defaultdict(set)
    home: dict[str, tuple] = {}
    for i, (_, verts) in enumerate(blocks):
        for v in verts:
            if v in cut:
                tree[("b", i)].add(("c", v))
                tree[("c", v)].add(("b", i))
            else:
                home[v] = ("b", i)
    for v in cut:
        home[v] = ("c", v)
    out: dict[tuple[str, str], tuple[str, str]] = {}
    for (x, y), conflict in sorted(apart.items(), key=lambda kv: kv[1]):
        if x not in home or y not in home:
            continue
        path = _tree_path(tree, home[x], home[y])
        for node in path or ():
            if node[0] == "b":
                for i in blocks[node[1]][0]:
                    u, v = edges[i]
                    out.setdefault((u, v), conflict)
    return out


def _blocks(adj, n_edges: int):
    """Biconnected blocks (each: its edge ids and its vertices) and cut vertices, by an
    iterative depth-first search (Hopcroft and Tarjan), so long chains need no recursion."""
    disc: dict[str, int] = {}
    low: dict[str, int] = {}
    blocks: list[tuple[list[int], set[str]]] = []
    cut: set[str] = set()
    stack: list[int] = []  # edge ids
    ends: dict[int, tuple[str, str]] = {}
    t = 0
    for root in sorted(adj):
        if root in disc:
            continue
        disc[root] = low[root] = t
        t += 1
        children = 0
        work = [(root, None, iter(sorted(adj[root])))]
        while work:
            v, via, it = work[-1]
            advanced = False
            for w, i in it:
                if i == via:
                    continue
                if w not in disc:
                    ends[i] = (v, w)
                    stack.append(i)
                    disc[w] = low[w] = t
                    t += 1
                    if v == root:
                        children += 1
                    work.append((w, i, iter(sorted(adj[w]))))
                    advanced = True
                    break
                if disc[w] < disc[v]:  # a back edge
                    ends[i] = (v, w)
                    stack.append(i)
                    low[v] = min(low[v], disc[w])
            if advanced:
                continue
            work.pop()
            if not work:
                continue
            parent = work[-1][0]
            low[parent] = min(low[parent], low[v])
            if low[v] >= disc[parent]:
                if parent != root:
                    cut.add(parent)
                ids, verts = [], set()
                while True:
                    i = stack.pop()
                    ids.append(i)
                    verts.update(ends[i])
                    if i == via:
                        break
                blocks.append((ids, verts))
        if children > 1:
            cut.add(root)
    assert sum(len(b[0]) for b in blocks) == n_edges
    return blocks, cut


def _tree_path(tree, start, goal):
    if start == goal:
        return [start]
    prev = {start: None}
    queue = deque([start])
    while queue:
        node = queue.popleft()
        for nxt in sorted(tree[node]):
            if nxt not in prev:
                prev[nxt] = node
                if nxt == goal:
                    path = [nxt]
                    while prev[path[-1]] is not None:
                        path.append(prev[path[-1]])
                    return path
                queue.append(nxt)
    return None


def new_id(first_record: str, attempt: int = 0) -> str:
    text = first_record if attempt == 0 else f"{first_record}|{attempt}"
    return "ent-" + hashlib.md5(text.encode()).hexdigest()[:16]


def assign_ids(
    clusters: list[list[str]],
    old_of: Mapping[str, str],
    seq_of: Mapping[str, int],
) -> dict:
    """Apply the rules above to one recompute.

    ``clusters``: the new clusters (sorted lists, ordered by their first record); ``old_of``:
    each record's entity id before the recompute (records new to the store are missing);
    ``seq_of``: each old id's sequence number in the registry.

    Returns ``ids`` (one per cluster, in order; ``None`` where a new id is needed),
    ``parents`` (the id a new cluster split from, or ``None``) and ``aliases`` (absorbed id ->
    kept id).
    """
    counts: dict[str, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    for i, c in enumerate(clusters):
        for r in c:
            o = old_of.get(r)
            if o is not None:
                counts[o][i] += 1
    heir: dict[str, int] = {}
    for o, by in counts.items():  # the larger part, then the part with the smallest record id
        heir[o] = min(by, key=lambda i: (-by[i], clusters[i][0]))
    inherits: dict[int, list[str]] = defaultdict(list)
    for o, i in heir.items():
        inherits[i].append(o)
    ids: list[str | None] = []
    parents: list[str | None] = []
    aliases: dict[str, str] = {}
    for i, _ in enumerate(clusters):
        got = sorted(inherits.get(i, []), key=lambda o: (seq_of.get(o, 0), o))
        if got:
            ids.append(got[0])
            parents.append(None)
            for o in got[1:]:
                aliases[o] = got[0]
            continue
        ids.append(None)
        held = {o: n for o, by in counts.items() for j, n in by.items() if j == i}
        parents.append(min(held, key=lambda o: (-held[o], seq_of.get(o, 0), o)) if held else None)
    return {"ids": ids, "parents": parents, "aliases": aliases}
