"""Shared frame publication and cold exits for one generated LLVM module.

Words are borrowed integers carrying the existing stackref bits. Publishing
never changes references; callers retain the canonical close/callback order.
"""
from llvmlite import ir


class FramePaths:
    def __init__(self,module,symbols,layout,nlocalsplus,*,frame_entry):
        self.module=module;self.symbols=symbols;self.layout=layout
        self.nlocalsplus=nlocalsplus;self.frame_entry=frame_entry
        self.syncs={};self.exits={}
        self.pointer=ir.IntType(8).as_pointer();self.word=ir.IntType(64)

    def _number(self,value):return ir.Constant(self.word,value)

    def _stack(self,builder,frame):
        locals_at=builder.gep(frame,[self._number(self.layout['locals_offset'])])
        return builder.gep(builder.bitcast(locals_at,self.word.as_pointer()),
                           [self._number(self.nlocalsplus)])

    def _sync(self,count):
        if count in self.syncs:return self.syncs[count]
        fn=ir.Function(self.module,ir.FunctionType(ir.VoidType(),
            [self.pointer]+[self.word]*count),'rc_ir_sync_'+str(count))
        fn.linkage='internal';fn.attributes.add('noinline');fn.attributes.add('nounwind')
        builder=ir.IRBuilder(fn.append_basic_block('entry'));frame=fn.args[0]
        stack=self._stack(builder,frame)
        for index,value in enumerate(fn.args[1:]):
            builder.store(value,builder.gep(stack,[self._number(index)]))
        position=builder.gep(frame,[self._number(self.layout['stackpointer_offset'])])
        builder.store(builder.gep(stack,[self._number(count)]),
                      builder.bitcast(position,self.word.as_pointer().as_pointer()))
        builder.ret_void();self.syncs[count]=fn
        return fn

    def publish(self,builder,frame,stack):
        return builder.call(self._sync(len(stack)),[frame]+list(stack))

    def _exit(self,count):
        if count in self.exits:return self.exits[count]
        prefix=[self.pointer,self.pointer,self.pointer] if self.frame_entry else [self.pointer,self.word]
        fn=ir.Function(self.module,ir.FunctionType(self.pointer,prefix+[self.word]*count),
                       'rc_ir_cold_exit_'+str(count))
        fn.linkage='internal';fn.attributes.add('noinline');fn.attributes.add('cold')
        builder=ir.IRBuilder(fn.append_basic_block('entry'));frame=fn.args[0]
        self.publish(builder,frame,fn.args[len(prefix):])
        if self.frame_entry:
            executor=builder.gep(fn.args[1],[self._number(self.layout['thread_executor_offset'])])
            builder.store(ir.Constant(self.pointer,None),builder.bitcast(executor,self.pointer.as_pointer()))
            builder.ret(fn.args[2])
        else:
            status=ir.IntType(32)
            leave=self.symbols.declare(self.module,'rc_ir_frame_leave_raw',status,
                                       [self.pointer,status,self.word])
            builder.call(leave,[frame,ir.Constant(status,0),fn.args[1]])
            builder.ret(ir.Constant(self.pointer,None))
        self.exits[count]=fn
        return fn

    def leave(self,builder,frame,thread,stack,destination,pc):
        prefix=[frame,thread,destination] if self.frame_entry else [frame,self._number(pc)]
        builder.ret(builder.call(self._exit(len(stack)),prefix+list(stack)))
