bl_info = {"name":"浮动参考图 | FloatRef", "author":"Codex", "version":(1,0,0),
           "blender":(5,3,1), "location":"3D View > N > 参考图", "category":"3D View"}
import bpy, gpu, blf, os, tempfile, subprocess, rna_keymap_ui
from bpy.props import BoolProperty, FloatProperty, PointerProperty, StringProperty
from bpy_extras.io_utils import ImportHelper
from gpu_extras.batch import batch_for_shader

_handle = _shader = None
_error = ""

def refresh(self, context):
    for window in context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()

class FR_Item(bpy.types.PropertyGroup):
    image: PointerProperty(type=bpy.types.Image, update=refresh)
    visible: BoolProperty(name="显示参考图", default=True, update=refresh)
    flip: BoolProperty(name="水平翻转", update=refresh)
    opacity: FloatProperty(name="不透明度", min=0, max=1, default=1, update=refresh)
    size: FloatProperty(name="尺寸", min=.05, max=1, default=.36, update=refresh)
    x: FloatProperty(name="左右", min=0, max=1, default=.03, update=refresh)
    y: FloatProperty(name="上下", min=0, max=1, default=.94, update=refresh)

    zoom: FloatProperty(name="局部放大",min=1,max=24,default=1,update=refresh)
    u: FloatProperty(default=0,min=0,max=1,update=refresh)
    v: FloatProperty(default=0,min=0,max=1,update=refresh)
    locked: BoolProperty(name="锁定",update=refresh)

class FR_Settings(bpy.types.PropertyGroup):
    # The original scene fields remain the first slot in older files.
    __annotations__=FR_Item.__annotations__.copy()
    extra: bpy.props.CollectionProperty(type=FR_Item)
    active: bpy.props.IntProperty(default=0,update=refresh)
    hidden: BoolProperty(name="全部隐藏",update=refresh)

_keys=[]
_edit=0
def slots(s):
    return [s,*s.extra]

def order(s):
    ids=[i for i,p in enumerate(slots(s)) if p.image and p.visible]
    if s.active in ids:
        ids.remove(s.active)
        ids.append(s.active)
    return ids

def current(s):
    return slots(s)[min(max(0,s.active),len(s.extra))]

def add(s,im):
    items=slots(s)
    i=next((j for j,p in enumerate(items) if not p.image),len(items))
    p=items[i] if i<len(items) else s.extra.add()
    p.image=im
    p.visible=True
    p.locked=p.flip=False
    p.size=.36
    p.opacity=p.zoom=1
    p.u=p.v=0
    p.x=.03+.47*(i%3)
    p.y=.94-.44*((i//3)%3)
    s.hidden=False
    s.active=i

def reset(p):
    p.zoom=1
    p.u=p.v=0

def clamp(x,top=1):
    return min(max(0,x),max(0,top))

def shader():
    global _shader
    if _shader is None:
        v = gpu.types.GPUStageInterfaceInfo("fr_uv_interface")
        v.smooth('VEC2','uv')
        s = gpu.types.GPUShaderCreateInfo()
        s.vertex_in(0,'VEC2','pos')
        s.vertex_in(1,'VEC2','texCoord')
        s.vertex_out(v)
        s.push_constant('MAT4','mvp')
        s.push_constant('FLOAT','opacity')
        s.sampler(0,'FLOAT_2D','tex')
        s.fragment_out(0,'VEC4','outColor')
        s.vertex_source("void main(){uv=texCoord; gl_Position=mvp*vec4(pos,0.0,1.0);}")
        s.fragment_source("""
        void main(){
            vec4 c=texture(tex,uv);
            outColor=vec4(c.rgb,c.a*opacity);
        }""")
        _shader=gpu.shader.create_from_info(s)
    return _shader

def bounds(area,r,p):
    left,right=8,8
    for part in area.regions:
        if part.width>1 and part.type in {'TOOLS','UI'}:
            if part.x<=r.x:
                left=max(left,part.x+part.width-r.x+8)
            else:
                right=max(right,r.x+r.width-part.x+8)
    W,H=max(1,r.width-left-right),max(1,r.height-16)
    a,b=p.image.size
    scale=min(W/max(a,1),H/max(b,1))*p.size
    w,h=a*scale,b*scale
    return left,8,W-w,H-h,w,h


def rect(c,p):
    l,b,dx,dy,w,h=bounds(c.area,c.region,p)
    return l+dx*p.x,b+dy*p.y,w,h

def inside(box,x,y):
    a,b,w,h=box
    return a<=x<a+w and b<=y<b+h

def quad(x,y,w,h):
    return ((x,y),(x+w,y),(x+w,y+h),(x,y+h))

def fill(box,color):
    sh=gpu.shader.from_builtin('UNIFORM_COLOR')
    batch=batch_for_shader(sh,'TRI_FAN',{'pos':quad(*box)})
    sh.bind()
    sh.uniform_float('color',color)
    batch.draw(sh)

def overlay(c,p):
    x,y,w,h=rect(c,p)
    if w<1 or h<1:
        return
    z=1/p.zoom
    a,b=min(p.u,1-z),min(p.v,1-z)
    left,right=(1-a,1-a-z) if p.flip else (a,a+z)
    sh=shader()
    batch=batch_for_shader(sh,'TRIS',{'pos':quad(x,y,w,h),
        'texCoord':((left,b),(right,b),(right,b+z),(left,b+z))},indices=((0,1,2),(0,2,3)))
    sh.bind()
    sh.uniform_float('mvp',gpu.matrix.get_projection_matrix() @ gpu.matrix.get_model_view_matrix())
    sh.uniform_float('opacity',p.opacity)
    sh.uniform_sampler('tex',gpu.texture.from_image(p.image))
    batch.draw(sh)

def buttons(c,p):
    x,y,w,h=rect(c,p)
    unit=c.preferences.system.ui_scale
    l,b,dx,dy,_,_=bounds(c.area,c.region,p)
    names=['还原','翻转','解锁' if p.locked else '锁定','隐藏','移除']
    step=min(48*unit,(dx+w)/len(names))
    x=max(l,min(x,l+dx+w-step*len(names)))
    ht=27*unit
    y=min(y+h+3,c.region.height-ht-6)
    return [(name,(x+i*step,y,step,ht)) for i,name in enumerate(names)]

def toolbar(c,p):
    x,y,w,h=rect(c,p)
    accent=(.23,.78,.92,1) if not p.locked else (1,.65,.18,1)
    for box in ((x,y,w,2),(x,y+h-2,w,2),(x,y,2,h),(x+w-2,y,2,h)):
        fill(box,accent)
    if not p.locked:
        d=min(14*c.preferences.system.ui_scale,w,h)
        fill((x+w-d,y,d,d),accent)
    for name,box in buttons(c,p):
        x,y,w,h=box
        fill(box,(.055,.072,.10,.97))
        blf.size(0,min(h*.49,w*.39))
        tw,th=blf.dimensions(0,name)
        blf.position(0,x+(w-tw)/2,y+(h-th)/2,0)
        blf.color(0,*((1,.52,.45,1) if name=='移除' else (.93,.96,1,1)))
        blf.draw(0,name)

def draw():
    global _error
    c=bpy.context
    s=c.scene.floatref
    if s.hidden:
        return
    old=gpu.state.blend_get()
    try:
        gpu.state.blend_set('ALPHA')
        items=slots(s)
        for i in order(s):
            overlay(c,items[i])
        if _edit==c.area.as_pointer() and s.active in order(s):
            toolbar(c,current(s))
        _error=''
    except Exception as ex:
        if str(ex)!=_error:
            print('FloatRef',repr(ex))
        _error=str(ex)
    finally:
        gpu.state.blend_set(old)

class FR_OT_open(bpy.types.Operator,ImportHelper):
    bl_idname='floatref.open'
    bl_label='添加参考图'
    files:bpy.props.CollectionProperty(type=bpy.types.OperatorFileListElement,options={'HIDDEN','SKIP_SAVE'})
    directory:StringProperty(subtype='DIR_PATH')
    filter_glob:StringProperty(default='*.png;*.jpg;*.jpeg;*.bmp;*.tif;*.tiff;*.webp',options={'HIDDEN'})
    def execute(self,c):
        paths=[os.path.join(self.directory,f.name) for f in self.files if f.name] or [self.filepath]
        count=0
        for path in paths:
            try:
                im=bpy.data.images.load(path,check_existing=False)
                if not im.size[0]:
                    bpy.data.images.remove(im)
                    raise ValueError('无法读取图片')
                im.pack()
                add(c.scene.floatref,im)
                count+=1
            except Exception as ex:
                self.report({'WARNING'},str(ex))
        return {'FINISHED'} if count else {'CANCELLED'}

def paste(s):
    # Isolate Windows clipboard access from Blender's UI and never replace clipboard contents.
    with tempfile.TemporaryDirectory() as folder:
        path=os.path.join(folder,'clipboard.png')
        script="""Add-Type -AssemblyName System.Windows.Forms
$ErrorActionPreference='Stop'
$im=[System.Windows.Forms.Clipboard]::GetImage()
if ($null -eq $im) {exit 3}
try {$im.Save($env:FLOATREF_PNG,[System.Drawing.Imaging.ImageFormat]::Png)} finally {$im.Dispose()}"""
        exe=os.path.join(os.environ['SystemRoot'],'System32','WindowsPowerShell','v1.0','powershell.exe')
        proc=subprocess.run([exe,'-NoProfile','-NonInteractive','-STA','-Command',script],
            env=dict(os.environ,FLOATREF_PNG=path),creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=10,capture_output=True)
        if proc.returncode==3:
            raise ValueError('剪贴板中没有图片，请先截图')
        if proc.returncode or not os.path.isfile(path):
            raise RuntimeError('无法读取 Windows 剪贴板')
        im=bpy.data.images.load(path,check_existing=False)
        im.name='参考截图'
        im.pack()
        add(s,im)

def remove(s):
    i=s.active
    if i>0:
        s.extra.remove(i-1)
    else:
        s.image=None
    s.active=next((i for i,p in enumerate(slots(s)) if p.image and p.visible),0)

def action(s,op):
    p=current(s)
    if op=='还原':
        reset(p)
    elif op=='翻转':
        p.u=clamp(1-1/p.zoom-p.u)
        p.flip=not p.flip
    elif op=='锁定' or op=='解锁':
        p.locked=not p.locked
    elif op=='隐藏':
        p.visible=False
        s.active=next(iter(order(s)),s.active)
    elif op=='移除':
        remove(s)

class FR_OT_manage(bpy.types.Operator):
    bl_idname='floatref.manage'
    bl_label='管理参考图'
    op:StringProperty()
    index:bpy.props.IntProperty()
    def execute(self,c):
        s=c.scene.floatref
        try:
            if self.op=='paste':
                paste(s)
            elif self.op=='select':
                s.active=self.index
                current(s).visible=True
                s.hidden=False
            elif self.op=='pack':
                for p in slots(s):
                    if p.image and not p.image.packed_file:
                        p.image.pack()
            else:
                action(s,self.op)
        except Exception as ex:
            self.report({'ERROR'},str(ex))
            return {'CANCELLED'}
        return {'FINISHED'}

class FR_OT_toggle(bpy.types.Operator):
    bl_idname='floatref.toggle'
    bl_label='显示或隐藏全部参考图'
    def execute(self,c):
        s=c.scene.floatref
        s.hidden=not s.hidden
        return {'FINISHED'}

def hit(c,s,x,y):
    items=slots(s)
    if not s.hidden:
        for i in reversed(order(s)):
            if inside(rect(c,items[i]),x,y):
                return i
    return -1

def resize(c,p,x,y,a,b,size):
    p.size=size
    l,d,dx,dy,w,h=bounds(c.area,c.region,p)
    if dx>.01:
        p.x=(x-l-w*a)/dx
    if dy>.01:
        p.y=(y-d-h*b)/dy

def zoom(p,a,b,factor):
    old=1/p.zoom
    p.zoom*=factor
    new=1/p.zoom
    p.u=clamp(p.u+a*(old-new),1-new)
    p.v=clamp(p.v+b*(old-new),1-new)

class FR_OT_edit(bpy.types.Operator):
    bl_idname='floatref.edit'
    bl_label='按住操作参考图'
    gesture:StringProperty(default='hold',options={'HIDDEN','SKIP_SAVE'})
    @classmethod
    def poll(cls,c):
        return bool(c.area and c.area.type=='VIEW_3D' and c.region and c.region.type=='WINDOW' and not _edit)

    def invoke(self,c,e):
        global _edit
        s=c.scene.floatref
        self.drag=None
        self.key=e.type
        self.quick=self.gesture!='hold'
        if self.quick:
            if c.mode!='OBJECT':
                return {'PASS_THROUGH'}
            idx=hit(c,s,e.mouse_region_x,e.mouse_region_y)
            if idx<0 or slots(s)[idx].locked:
                return {'PASS_THROUGH'}
            s.active=idx
            self.begin(c,current(s),e,self.gesture)
        elif e.type in {'NONE','RET'}:
            return {'CANCELLED'}
        _edit=c.area.as_pointer()
        c.area.header_text_set('参考图   左键移动   |   滚轮局部缩放   |   中键平移   |   Shift + 滚轮调尺寸   |   Ctrl + V 粘贴   |   H 显隐')
        c.area.tag_redraw()
        if self.drag=='opacity':
            self.start_alpha=current(s).opacity
            self.alpha_header(c,self.start_alpha)
        c.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def alpha_header(self,c,value):
        c.area.header_text_set(f'参考图不透明度  {value:.0%}    左拖减小 · 右拖增大    松开确认 · Esc 取消')

    def begin(self,c,p,e,kind):
        x,y,w,h=rect(c,p)
        mx,my=e.mouse_region_x,e.mouse_region_y
        self.drag=kind
        self.start=(mx,my,p.x,p.y,p.size,p.zoom,p.u,p.v)
        self.anchor=((mx-x)/max(w,1),(my-y)/max(h,1))
        self.box=(x,y,w,h)

    def move(self,c,p,e):
        mx,my=e.mouse_region_x,e.mouse_region_y
        sx,sy,_,_,size,_,u,v=self.start
        x,y,w,h=self.box
        if self.drag=='move':
            resize(c,p,mx,my,*self.anchor,p.size)
        elif self.drag=='pan':
            p.u=clamp(u-(mx-sx)/max(w,1)/p.zoom,1-1/p.zoom)
            p.v=clamp(v-(my-sy)/max(h,1)/p.zoom,1-1/p.zoom)
        elif self.drag=='corner':
            factor=1+((mx-sx)*w-(my-sy)*h)/max(w*w+h*h,1)
            resize(c,p,x,y+h,0,1,size*factor)
        elif self.drag=='scale':
            resize(c,p,sx,sy,*self.anchor,size*2**((my-sy)/180))

    def finish(self,c):
        global _edit
        _edit=0
        if c.area:
            c.area.header_text_set(None)
            c.area.tag_redraw()
        return {'FINISHED'}

    def cancel(self,c):
        self.finish(c)

    def modal(self,c,e):
        try:
            return self.handle(c,e)
        except Exception as ex:
            self.report({'ERROR'},str(ex))
            return self.finish(c)

    def handle(self,c,e):
        s=c.scene.floatref
        p=current(s)
        if self.drag=='opacity':
            if e.type in {'ESC','RIGHTMOUSE','WINDOW_DEACTIVATE'}:
                p.opacity=self.start_alpha
                return self.finish(c)
            if e.type=='MOUSEMOVE':
                p.opacity=clamp(self.start_alpha+(e.mouse_region_x-self.start[0])/(300*c.preferences.system.ui_scale))
                self.alpha_header(c,p.opacity)
            if e.type==self.key and e.value=='RELEASE':
                return self.finish(c)
            return {'RUNNING_MODAL'}
        if e.type=='WINDOW_DEACTIVATE' or (e.type==self.key and e.value=='RELEASE'):
            return self.finish(c)
        if e.type=='ESC':
            if self.drag:
                p.x,p.y,p.size,p.zoom,p.u,p.v=self.start[2:]
            return self.finish(c)
        if e.alt and e.type=='RIGHTMOUSE' and c.mode=='EDIT_MESH':
            self.finish(c)
            return {'FINISHED','PASS_THROUGH'}
        if e.type in {'LEFTMOUSE','MIDDLEMOUSE'} and e.value=='RELEASE':
            self.drag=None
            return {'RUNNING_MODAL'}
        if self.drag and e.type=='MOUSEMOVE':
            self.move(c,p,e)
        elif e.type=='V' and e.ctrl and e.value=='PRESS' and not self.drag and not e.is_repeat:
            paste(s)
        elif e.type=='H' and e.value=='PRESS' and not self.drag and not e.is_repeat:
            s.hidden=not s.hidden
        elif e.value in {'PRESS','DOUBLE_CLICK'} and not s.hidden:
            mx,my=e.mouse_region_x,e.mouse_region_y
            if e.type=='LEFTMOUSE' and not self.drag and s.active in order(s):
                for name,box in buttons(c,p):
                    if inside(box,mx,my):
                        action(s,name)
                        return {'RUNNING_MODAL'}
            i=s.active if self.drag else hit(c,s,mx,my)
            if i<0:
                return {'RUNNING_MODAL'}
            if e.type not in {'LEFTMOUSE','MIDDLEMOUSE','WHEELUPMOUSE','WHEELDOWNMOUSE'}:
                return {'RUNNING_MODAL'}
            s.active=i
            p=current(s)
            if p.locked:
                return {'RUNNING_MODAL'}
            x,y,w,h=rect(c,p)
            a,b=clamp((mx-x)/max(w,1)),clamp((my-y)/max(h,1))
            if e.type.startswith('WHEEL'):
                f=1.18 if e.type=='WHEELUPMOUSE' else 1/1.18
                if e.shift or self.drag=='move':
                    resize(c,p,mx,my,a,b,p.size*f)
                else:
                    zoom(p,a,b,f)
            elif e.type=='MIDDLEMOUSE':
                self.begin(c,p,e,'pan')
            elif e.value=='DOUBLE_CLICK':
                reset(p)
            else:
                d=16*c.preferences.system.ui_scale
                kind='corner' if mx>x+w-d and my<y+d else 'move'
                self.begin(c,p,e,kind)
        return {'RUNNING_MODAL'}

def button(row,text,op,index=0,active=False):
    o=row.operator('floatref.manage',text=text,depress=active)
    o.op=op
    o.index=index

def shortcut(c,idname):
    km=c.window_manager.keyconfigs.user.keymaps.get('3D View')
    if km:
        for k in km.keymap_items:
            if k.idname==idname and k.active:
                return k.to_string()
    return '未绑定'

class FR_PT_panel(bpy.types.Panel):
    bl_space_type='VIEW_3D'
    bl_region_type='UI'
    bl_category='参考图'
    bl_label='浮动参考图  1.0.0'
    def draw(self,c):
        s=c.scene.floatref
        a=self.layout
        row=a.row(align=True)
        row.operator('floatref.open',text='添加图片',icon='FILE_FOLDER')
        button(row,'粘贴截图','paste')
        a.operator('floatref.toggle',text=('显示全部' if s.hidden else '隐藏全部')+'    '+shortcut(c,'floatref.toggle'))
        a.label(text='按住 '+shortcut(c,'floatref.edit')+' 操作图片')
        a.label(text='左键移动 · 中键平移 · 滚轮放大')
        a.label(text='Shift + 滚轮调尺寸 · Ctrl + V 粘贴')
        if c.mode=='EDIT_MESH':
            a.label(text='Alt + 右键拖动套索选择')
        if _error:
            a.label(text=_error,icon='ERROR')
        items=slots(s)
        for i,p in enumerate(items):
            if not p.image:
                continue
            row=a.row(align=True)
            row.prop(p,'visible',text='',icon='HIDE_OFF' if p.visible else 'HIDE_ON')
            button(row,p.image.name,'select',i,s.active==i)
            row.prop(p,'locked',text='',icon='LOCKED' if p.locked else 'UNLOCKED')
        p=current(s)
        if p.image:
            box=a.box()
            col=box.column(align=True)
            col.enabled=not p.locked
            for k in ('size','opacity','x','y'):
                col.prop(p,k,slider=True)
            col.label(text='内部缩放  %.2f ×'%p.zoom)
            row=col.row(align=True)
            button(row,'还原局部','还原')
            button(row,'水平翻转','翻转',active=p.flip)
            button(box,'移除当前参考图','移除')
        if any(t.image and not t.image.packed_file for t in items):
            button(a,'打包未嵌入的图片','pack')

class FR_Preferences(bpy.types.AddonPreferences):
    bl_idname=__name__
    def draw(self,c):
        a=self.layout
        a.label(text='操作键请使用按下触发，松开退出。')
        kc=c.window_manager.keyconfigs.user
        for name in ('3D View','Object Mode'):
            km=kc.keymaps.get(name)
            if not km:
                continue
            for k in km.keymap_items:
                if k.idname not in {'floatref.edit','floatref.toggle'}:
                    continue
                label={'hold':'按住进入操作模式','move':'物体模式 · 移动','scale':'物体模式 · 缩放','opacity':'物体模式 · 不透明度'}
                a.label(text=label.get(getattr(k.properties,'gesture',''),'全部显隐'))
                a.context_pointer_set('keymap',km)
                rna_keymap_ui.draw_kmi([],kc,km,k,a,0)

classes=(FR_Item,FR_Settings,FR_OT_open,FR_OT_manage,FR_OT_toggle,FR_OT_edit,FR_PT_panel,FR_Preferences)

def register():
    global _handle
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.floatref=PointerProperty(type=FR_Settings)
    _handle=bpy.types.SpaceView3D.draw_handler_add(draw,(),'WINDOW','POST_PIXEL')
    kc=bpy.context.window_manager.keyconfigs.addon
    if kc:
        view=kc.keymaps.new(name='3D View',space_type='VIEW_3D')
        obj=kc.keymaps.new(name='Object Mode',space_type='EMPTY')
        mesh=kc.keymaps.new(name='Mesh',space_type='EMPTY')
        def bind(km,op,key,trigger='PRESS',**mods):
            k=km.keymap_items.new(op,key,trigger,head=True,**mods)
            _keys.append((km,k))
            return k
        bind(view,'floatref.edit','F7')
        bind(view,'floatref.toggle','F6',ctrl=True,shift=True)
        bind(obj,'floatref.edit','LEFTMOUSE',alt=True).properties.gesture='move'
        bind(obj,'floatref.edit','LEFTMOUSE',alt=True,shift=True).properties.gesture='scale'
        bind(obj,'floatref.edit','LEFTMOUSE',alt=True,shift=True,ctrl=True).properties.gesture='opacity'
        bind(mesh,'view3d.select_lasso','RIGHTMOUSE','CLICK_DRAG',alt=True).properties.mode='SET'

def unregister():
    global _handle,_shader,_edit
    for km,k in _keys:
        km.keymap_items.remove(k)
    _keys.clear()
    bpy.types.SpaceView3D.draw_handler_remove(_handle,'WINDOW')
    _handle=_shader=None
    _edit=0
    del bpy.types.Scene.floatref
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)

if __name__=='__main__':
    register()
