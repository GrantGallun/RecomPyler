"""Experimental snapshot for repeated integer-weight shortest-path queries."""
from libcpp.vector cimport vector
from libcpp.queue cimport priority_queue
from libcpp.utility cimport pair
from libc.limits cimport LLONG_MAX
import networkx as nx


ctypedef pair[long long, Py_ssize_t] Arrival
ctypedef pair[long long, Arrival] Entry


cdef class PackedGraph:
    """Freeze one simple graph. Rebuild after any node, edge or weight change."""
    cdef list labels
    cdef dict ids
    cdef vector[Py_ssize_t] offsets, destinations
    cdef vector[long long] weights

    def __init__(self, graph, weight="weight"):
        if self.labels is not None:
            raise RuntimeError("create a fresh snapshot")
        if type(graph) is not nx.Graph and type(graph) is not nx.DiGraph:
            raise TypeError("requires a simple Graph or DiGraph")
        if type(weight) is not str:
            raise TypeError("requires an attribute name")
        self.labels = list(graph)
        self.ids = {node: i for i, node in enumerate(self.labels)}
        # An accepted shortest path is simple. Reserve space for one more
        # edge during relaxation and keep LLONG_MAX as the unseen sentinel.
        limit = (LLONG_MAX - 1) // max(1, len(self.labels))
        self.offsets.push_back(0)
        for node in self.labels:
            for other, data in graph.adj[node].items():
                cost = data.get(weight, 1)
                if cost is None:
                    continue
                if type(cost) is not int or not 0 <= cost <= limit:
                    raise ValueError("requires bounded nonnegative Python integer weights")
                self.destinations.push_back(self.ids[other])
                self.weights.push_back(cost)
            self.offsets.push_back(self.destinations.size())

    def distances(self, source):
        cdef Py_ssize_t start, u, v, edge
        cdef long long serial = 0, d, alt
        cdef vector[long long] best
        cdef priority_queue[Entry] heap
        cdef Entry current
        cdef dict result = {}
        if self.labels is None or self.offsets.size() != len(self.labels) + 1:
            raise ValueError("incomplete graph snapshot")
        if source not in self.ids:
            raise nx.NodeNotFound(source)
        start = self.ids[source]
        best.assign(len(self.labels), LLONG_MAX)
        best[start] = 0
        heap.push(Entry(0, Arrival(0, start)))
        while not heap.empty():
            current = heap.top()
            heap.pop()
            d = -current.first
            u = current.second.second
            if d != best[u]:
                continue
            result[self.labels[u]] = d
            for edge in range(self.offsets[u], self.offsets[u + 1]):
                v = self.destinations[edge]
                alt = d + self.weights[edge]
                if alt < best[v]:
                    best[v] = alt
                    serial += 1
                    # priority_queue is a max heap. FIFO ties preserve the
                    # insertion order of the reference distance dictionary.
                    heap.push(Entry(-alt, Arrival(-serial, v)))
        return result
