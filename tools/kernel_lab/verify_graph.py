"""Compare the packed snapshot with NetworkX on randomized simple graphs."""
from pathlib import Path
import random
import sys

import networkx as nx

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / ".cache" / "kernel_lab" / "lib"))
from _rp_graph import PackedGraph


def main():
    rng = random.Random(3279)
    queries = 0
    for kind in (nx.Graph, nx.DiGraph):
        for trial in range(50):
            graph = kind()
            nodes = [(i, str(i)) if i % 2 else i for i in range(rng.randrange(1, 65))]
            graph.add_nodes_from(nodes)
            # Include disconnected components, self-loops, ties, zero-cost
            # cycles, missing weights, and hidden edges.
            for _ in range(rng.randrange(8 * len(nodes))):
                a, b = rng.choices(nodes, k=2)
                attrs = {} if rng.randrange(5) == 0 else {"cost": rng.choice([0, 1, 2, 8, None])}
                graph.add_edge(a, b, **attrs)
            snapshot = PackedGraph(graph, "cost")
            for node in nodes:
                expected = nx.single_source_dijkstra_path_length(graph, node, weight="cost")
                actual = snapshot.distances(node)
                if list(expected.items()) != list(actual.items()):
                    raise AssertionError((kind, trial, node, expected, actual))
                queries += 1

    g = nx.Graph()
    g.add_edge("a", "b", weight=1)
    first = PackedGraph(g)
    g["a"]["b"]["weight"] = 2
    assert first.distances("a")["b"] == 1
    assert PackedGraph(g).distances("a")["b"] == 2
    for invalid in (-1, 1.25, True, 2**63):
        g["a"]["b"]["weight"] = invalid
        try:
            PackedGraph(g)
        except ValueError:
            continue
        raise AssertionError(invalid)
    for unsupported in (nx.MultiGraph(), nx.MultiDiGraph()):
        try:
            PackedGraph(unsupported)
        except TypeError:
            continue
        raise AssertionError(unsupported)
    try:
        first.distances("absent")
    except nx.NodeNotFound:
        pass
    else:
        raise AssertionError("expected NodeNotFound")
    print(f"{queries} ordered distance dictionaries matched across 100 graphs")


if __name__ == "__main__":
    main()
