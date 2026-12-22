"""Finite, monotone object-origin/effect summaries of checked heap IR.

The analysis does not infer nonescape from profiling. Unknown object calls
capture their arguments. Storage and identity observations are conservative;
only explicit object parameters and generator-recorded object allocations
seed the origin domain. Numeric expressions never inherit pointer taint.
"""
import ast
from collections import defaultdict
from dataclasses import dataclass, field


@dataclass
class FunctionIR:
    name: str
    source: str
    object_params: tuple = ()
    allocations: dict = field(default_factory=dict)
    object_return: bool = False
    constructor: bool = False


class EscapeAnalysis:
    def __init__(self, functions):
        self.functions={f.name:f for f in functions}
        self.trees={n:ast.parse(f.source).body[0] for n,f in self.functions.items()}
        # Trees are immutable throughout this analysis. Keep structural work
        # local to the instance; summary-dependent origin transfer stays live.
        self._nodes={n:tuple(ast.walk(tree)) for n,tree in self.trees.items()}
        self._parents={n:{child:parent for parent in nodes for child in ast.iter_child_nodes(parent)}
                       for n,nodes in self._nodes.items()}
        self._unparsed={}
        self.summaries={n:self.empty(n) for n in self.functions}
        self.events={}
        self.origins={}
        # The domain consists only of finite parameter positions, allocation
        # IDs, field offsets and call edges, so optimistic iteration terminates.
        for iteration in range(1,1001):
            changed=False
            for name in self.functions:
                summary,events=self.scan(name)
                if summary!=self.summaries[name]:changed=True;self.summaries[name]=summary
                self.events[name]=events
            if not changed:break
        else:raise RuntimeError('escape summary fixed point did not settle')
        self.iterations=iteration
        self.allocations={}
        self._local_records = defaultdict(list)
        self._records = {}
        by_origin = defaultdict(list)
        for events in self.events.values():
            for token, kind, conditional, detail in events:
                if not token.startswith('@'):
                    by_origin[token].append((kind, conditional, detail))
        returned_tokens = {t for s in self.summaries.values() for t in s['fresh_returns']}
        for name,f in self.functions.items():
            for variable,cls in f.allocations.items():
                token=name+':'+variable
                ev=by_origin.get(token, ())
                capture=[x for x in ev if x[0]=='captured'];observe=any(x[0]=='identity' for x in ev)
                returned=token in returned_tokens
                passed=sorted({x[2] for x in ev if x[0]=='passed' and not self.functions[x[2].rsplit(':',1)[0]].constructor})
                category=('d' if capture and all(x[1] for x in capture) and not observe else 'e') if capture or observe else 'c' if returned else 'b' if passed else 'a'
                self.allocations[token]={'function':name,'variable':variable,'record':getattr(cls,'__qualname__',str(cls)), 'class':category,'captured':bool(capture),'identity_observed':observe,'returned_fresh':returned,'passed_to':passed, 'mutated':sorted({x[2] for x in ev if x[0]=='mutated'})}
                self._records[token] = cls
                if category in ('a', 'b'):
                    self._local_records[name].append(token)

    def local_records(self, name, enabled):
        """Only local and noncapturing passed records can start as fields."""
        for token in self._local_records.get(name, ()):
            row = self.allocations[token]
            if row['class'] in enabled:
                yield token, row, self._records[token]

    def fresh_record(self, name):
        """One return layout, with neither a borrowed nor an unknown origin.

        The caller still has to prove each use. A published instance from a
        different invocation of the same factory must not veto a private one.
        """
        s = self.summaries[name]
        if (not self.functions[name].object_return or s['return_unknown']
                or s['return_aliases'] or not s['fresh_returns']):
            return None
        classes = {self._records[t] for t in s['fresh_returns']}
        return next(iter(classes)) if len(classes) == 1 else None

    def can_pass_fields(self, name, index):
        effect = self.summaries[name]['parameters'][index]
        return effect['object'] and not effect['captured'] and not effect['identity_observed']

    def readonly_inputs(self, name):
        summary = self.summaries.get(name)
        return summary is not None and all(
            self.can_pass_fields(name, i) and not effect['mutated']
            for i, effect in enumerate(summary['parameters']) if effect['object'])

    def fresh_receivers(self, entry, receiver_index):
        """Follow only checked arguments that can feed a constructor receiver.

        An external, missing or ambiguous actual blocks native writeback.
        Recursion is valid only when the forwarding cycle has a fresh seed.
        """
        constructors = {n for n, f in self.functions.items() if f.constructor}
        if not constructors:
            return True
        callers = defaultdict(list)
        for name, nodes in self._nodes.items():
            for node in nodes:
                if isinstance(node, ast.Call) and self.callee(node) in self.functions:
                    callers[self.callee(node)].append((name, node))

        def actuals(name, arg):
            if isinstance(arg, ast.Name):
                return self.origins[name].get(arg.id, ())
            if isinstance(arg, ast.IfExp):
                left, right = actuals(name, arg.body), actuals(name, arg.orelse)
                return set(left).union(right) if left and right else ()
            if isinstance(arg, ast.Call) and self.callee(arg) in self.functions:
                s = self.summaries[self.callee(arg)]
                if s['return_unknown']:
                    return ()
                result = set(s['fresh_returns'])
                for i in s['return_aliases']:
                    origins = actuals(name, arg.args[i]) if i < len(arg.args) else ()
                    if not origins:
                        return ()
                    result.update(origins)
                return result
            return ()

        pending = [(n, receiver_index) for n in constructors if callers[n]]
        visited, seeded = set(), set()
        forwards = defaultdict(set)
        while pending:
            slot = pending.pop()
            if slot in visited:
                continue
            visited.add(slot)
            callee, i = slot
            if callee == entry or not callers[callee]:
                return False
            for name, call in callers[callee]:
                origins = actuals(name, call.args[i]) if i < len(call.args) else ()
                if not origins:
                    return False
                for origin in origins:
                    if origin in self._records:
                        seeded.add(slot)
                    elif origin.startswith('@'):
                        source = (name, int(origin[1:]))
                        forwards[source].add(slot)
                        pending.append(source)
                    else:
                        return False
        pending = list(seeded)
        while pending:
            for dest in forwards[pending.pop()] - seeded:
                seeded.add(dest)
                pending.append(dest)
        return seeded == visited

    def empty(self,name):
        args=[a.arg for a in self.trees[name].args.args]
        return {'parameters':[{'name':p,'object':p in self.functions[name].object_params,'captured':False,'capture_conditional':False,'returned':False,'identity_observed':False,'mutated':[],'passed_to':[]} for p in args], 'return_aliases':[], 'fresh_returns':[], 'return_unknown':False}

    @staticmethod
    def callee(call):
        return call.func.id if isinstance(call.func,ast.Name) else None

    def _text(self,node):
        text=self._unparsed.get(node)
        if text is None:
            text=self._unparsed[node]=ast.unparse(node)
        return text

    def scan(self,name):
        f,tree=self.functions[name],self.trees[name]
        params=[a.arg for a in tree.args.args]
        env={p:{'@'+str(i)} for i,p in enumerate(params) if p in f.object_params}
        for variable in f.allocations:env[variable]={name+':'+variable}
        events=set();aliases=set();fresh=set();unknown=False
        nodes,parents=self._nodes[name],self._parents[name]

        def origin(node):
            if isinstance(node,ast.Name):return env.get(node.id,set())
            if isinstance(node,ast.Subscript):return {'?'}
            if isinstance(node,ast.IfExp):return origin(node.body)|origin(node.orelse)
            if isinstance(node,ast.BinOp):return origin(node.left)|origin(node.right)
            if isinstance(node,ast.UnaryOp):return origin(node.operand)
            if isinstance(node,ast.Call) and isinstance(node.func,ast.Attribute) and self._text(node.func) in ('np.uint64','np.int64'):return origin(node.args[0])
            if isinstance(node,(ast.Tuple,ast.List,ast.Set)):return set().union(*(origin(x) for x in node.elts)) if node.elts else set()
            if isinstance(node,ast.Call) and self.callee(node) in self.functions:
                callee=self.callee(node);s=self.summaries[callee]
                if not self.functions[callee].object_return:return set()
                result=set(s['fresh_returns'])
                for i in s['return_aliases']:
                    if i<len(node.args):result |= origin(node.args[i])
                if s['return_unknown']:
                    result.add('?')
                    for arg in node.args:result |= origin(arg)
                return result
            # An opaque return mixed with a fresh allocation must not
            # disappear at a join simply because it lacks a tracked token.
            if isinstance(node, ast.Call) and self.callee(node) != 'alloc':
                return {'?'}
            return set()

        # Local names represent joins over all reaching definitions. These
        # unions are deliberately path insensitive; a mixed identity never gets
        # silently selected from the last syntactic assignment.
        for _ in range(len(nodes)+1):
            changed=False
            for x in nodes:
                if isinstance(x,ast.Assign):
                    values=origin(x.value)
                    for target in x.targets:
                        if isinstance(target,ast.Name):
                            old=env.setdefault(target.id,set());new=old|values
                            if new!=old:env[target.id]=new;changed=True
            if not changed:break

        def conditional(node):
            p=parents.get(node)
            while p is not None and p is not tree:
                if isinstance(p,(ast.If,ast.IfExp,ast.For,ast.While,ast.Try)):return True
                p=parents.get(p)
            return False

        allocation_nodes={}
        for x in nodes:
            if isinstance(x,ast.Assign) and len(x.targets)==1 and isinstance(x.targets[0],ast.Name) and x.targets[0].id in f.allocations:
                allocation_nodes[name+':'+x.targets[0].id]=x
        def controls(node):
            result=set();p=parents.get(node)
            while p is not None and p is not tree:
                if isinstance(p,(ast.If,ast.IfExp,ast.For,ast.While,ast.Try)):result.add(id(p))
                p=parents.get(p)
            return result
        def emit(origins,kind,node,detail='',force_conditional=False):
            for token in origins:
                local=allocation_nodes.get(token)
                is_conditional=bool(controls(node)-controls(local)) if local is not None else conditional(node)
                if token!='?':events.add((token,kind,force_conditional or is_conditional,detail))

        def address(node):
            while isinstance(node,ast.Call) and isinstance(node.func,ast.Attribute) and self._text(node.func) in ('np.uint64','np.int64') and len(node.args)==1:node=node.args[0]
            offset=0
            while isinstance(node,ast.BinOp) and isinstance(node.op,ast.Add) and isinstance(node.right,ast.Constant) and type(node.right.value) is int:
                offset+=node.right.value;node=node.left
                while isinstance(node,ast.Call) and isinstance(node.func,ast.Attribute) and self._text(node.func) in ('np.uint64','np.int64') and len(node.args)==1:node=node.args[0]
            return origin(node),offset

        for x in nodes:
            if isinstance(x,ast.Assign):
                for target in x.targets:
                    if isinstance(target,ast.Subscript):
                        base,offset=address(target.slice)
                        emit(base,'mutated',x,self._text(target.value)+':'+str(offset))
                        emit(origin(x.value),'captured',x,'store')
                    elif isinstance(target,ast.Attribute):emit(origin(x.value),'captured',x,'attribute store')
                    elif not isinstance(target,ast.Name):emit(origin(x.value),'captured',x,'unsupported binding')
            elif isinstance(x,ast.AugAssign) and isinstance(x.target,ast.Subscript):
                base,offset=address(x.target.slice);emit(base,'mutated',x,self._text(x.target.value)+':'+str(offset))
            elif isinstance(x,ast.Call):
                callee=self.callee(x)
                # Physical-index casts observe an address, not Python identity.
                if isinstance(x.func,ast.Attribute) and self._text(x.func) in ('np.uint64','np.int64'):continue
                for keyword in x.keywords:
                    emit(origin(keyword.value), 'captured', x, 'unsupported keyword')
                if callee in self.functions:
                    summary=self.summaries[callee]
                    for i,arg in enumerate(x.args):
                        sources=origin(arg);emit(sources,'passed',x,callee+':'+str(i))
                        if i>=len(summary['parameters']):emit(sources,'captured',x,'unknown arity');continue
                        effect=summary['parameters'][i]
                        if effect['captured']:emit(sources,'captured',x,'callee '+callee,effect['capture_conditional'])
                        if effect['identity_observed']:emit(sources,'identity',x,'callee '+callee)
                        for field in effect['mutated']:emit(sources,'mutated',x,field)
                elif callee!='alloc':
                    if isinstance(x.func, ast.Attribute):
                        emit(origin(x.func.value), 'captured', x, 'unknown method')
                    for arg in x.args:emit(origin(arg),'captured',x,'unknown callee '+self._text(x.func))
            elif isinstance(x,ast.Compare):
                # Compiler-inserted nullable/sentinel tests do not compare two
                # object identities. All other direct object comparisons do.
                sentinel=(len(x.ops)==1 and isinstance(x.ops[0],(ast.Lt,ast.GtE)) and len(x.comparators)==1 and isinstance(x.comparators[0],ast.Constant) and x.comparators[0].value==0)
                if not sentinel:
                    emit(origin(x.left),'identity',x,'compare')
                    for rhs in x.comparators:emit(origin(rhs),'identity',x,'compare')
            elif isinstance(x,ast.Return) and x.value is not None:
                # The checked object ABI uses -1 for failure/default returns.
                # It is not an unknown successful object origin.
                if isinstance(x.value,ast.UnaryOp) and isinstance(x.value.op,ast.USub) and isinstance(x.value.operand,ast.Constant) and x.value.operand.value==1:continue
                sources=origin(x.value)
                if f.object_return:
                    for token in sources:
                        if token.startswith('@'):aliases.add(int(token[1:]))
                        elif token=='?':unknown=True
                        else:fresh.add(token)
                    if not sources and not isinstance(x.value,ast.Constant) and not (isinstance(x.value,ast.Name) and x.value.id in env):unknown=True
                elif sources:emit(sources,'captured',x,'aggregate or untyped return')
        self.origins[name]={key:set(value) for key,value in env.items()}
        result=self.empty(name)
        for token,kind,cond,detail in events:
            if not token.startswith('@'):continue
            effect=result['parameters'][int(token[1:])]
            if kind=='captured':effect['captured']=True
            elif kind=='identity':effect['identity_observed']=True
            elif kind=='mutated':effect['mutated'].append(detail)
            elif kind=='passed':effect['passed_to'].append(detail)
        for i,effect in enumerate(result['parameters']):
            effect['returned']=i in aliases
            capture_events=[cond for token,kind,cond,detail in events if token=='@'+str(i) and kind=='captured']
            effect['capture_conditional']=bool(capture_events) and all(capture_events)
            effect['mutated']=sorted(set(effect['mutated']));effect['passed_to']=sorted(set(effect['passed_to']))
        result.update(return_aliases=sorted(aliases),fresh_returns=sorted(fresh),return_unknown=unknown)
        return result,events

    def report(self):
        return {'iterations':self.iterations,'summaries':self.summaries,'allocations':self.allocations}
