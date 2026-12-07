import bpy
import numpy as np
from bpy.app.handlers import persistent
from .CurveData import get_edit_objects, curves_point_selection

# 編集中の Curves の選択中のポイントに、float のアトリビュートの値を設定する(Curves専用)
# *****************************************************************************
# ・対象は「ポイント」ドメインの FLOAT アトリビュート(既存のものから選ぶ)
# ・値は全フレーム共通(キーは打たない)
# ・tilt / nurbs_weight はキーで動かす値なので対象外(設定してもキーで上書きされるため)
# ・旧Curveはアトリビュートを持てないので対象外
# ・ポイントの選択やアトリビュートを変えたら、Value に「最後に選んだポイント」の値を読み込む
#   (Curves にはアクティブポイントが無いので、選択の差分から最後に選んだポイントを覚えておく)

EXCLUDE_ATTRIBUTES = {'tilt', 'nurbs_weight'}

# Enumのアイテムは参照を保持しておかないと文字化けするため、モジュールで保持する
_enum_items = []


def is_target_attribute(attr):
    return (attr.domain == 'POINT' and attr.data_type == 'FLOAT'
            and not attr.name.startswith('.') and attr.name not in EXCLUDE_ATTRIBUTES)

def get_attribute_names(obj):
    if obj is None or obj.type != 'CURVES':
        return []
    return sorted(attr.name for attr in obj.data.attributes if is_target_attribute(attr))

def attribute_items(self, context):
    global _enum_items
    names = get_attribute_names(context.active_object)
    _enum_items = [(name, name, "") for name in names]
    if not _enum_items:
        _enum_items = [('NONE', "(float point attribute なし)", "")]
    return _enum_items


# 選択の読み取り(点数が多くても重くならないよう numpy で読む)
# *****************************************************************************
def _read_bools(attr):
    n = len(attr.data)
    if attr.data_type == 'BOOLEAN':
        arr = np.zeros(n, dtype=bool)
        attr.data.foreach_get("value", arr)
        return arr
    arr = np.zeros(n, dtype=np.float32)
    attr.data.foreach_get("value", arr)
    return arr > 0.0

# 選択中のポイント番号の配列(ハンドルの選択も含む、カーブ選択ならそのカーブの全ポイント)
def selected_point_indices(data):
    count = len(data.points)
    names = ('.selection', '.selection_handle_left', '.selection_handle_right')
    attrs = [data.attributes.get(n) for n in names]
    if attrs[0] is None:
        return np.arange(count)
    result = np.zeros(count, dtype=bool)
    curve_counts = None
    for attr in attrs:
        if attr is None:
            continue
        values = _read_bools(attr)
        if attr.domain == 'CURVE':
            if curve_counts is None:
                curve_counts = np.array([c.points_length for c in data.curves], dtype=np.int64)
            result |= np.repeat(values, curve_counts)
        else:
            result |= values
    return np.flatnonzero(result)

# 選択中の値の (点数, 最後に選んだポイントの値, 最小, 最大)。選択が無ければ None
def selected_values(obj, name):
    if obj is None or obj.type != 'CURVES':
        return None
    attr = obj.data.attributes.get(name)
    if attr is None or not is_target_attribute(attr):
        return None
    idx = selected_point_indices(obj.data)
    if len(idx) == 0:
        return None
    values = np.zeros(len(attr.data), dtype=np.float32)
    attr.data.foreach_get("value", values)
    sel = values[idx]
    active = get_active_point(obj, idx)
    return len(idx), float(values[active]), float(sel.min()), float(sel.max())


# 最後に選んだポイント
# *****************************************************************************
_prev_selection = {}   # オブジェクト名 -> 前回の選択(ポイント番号の配列)
_history = {}          # オブジェクト名 -> 選んだ順のポイント番号(新しいものが最後)
HISTORY_MAX = 256

# 選択の変化から、選んだ順の履歴を更新する
def update_active_point(obj, idx):
    prev = _prev_selection.get(obj.name)
    history = _history.setdefault(obj.name, [])
    if prev is not None:
        added = np.setdiff1d(idx, prev, assume_unique=True)
        if len(added) > 0:
            # 新しく選ばれたもの(カーブ選択なら、そのカーブの先頭のポイント)
            point = int(added[0])
            if point in history:
                history.remove(point)
            history.append(point)
            del history[:-HISTORY_MAX]
    _prev_selection[obj.name] = idx

# 最後に選んだポイント(選択が外れたものは飛ばして1つ前へ。履歴が無ければ選択中の先頭)
def get_active_point(obj, idx):
    history = _history.get(obj.name, [])
    selected = set(idx.tolist()) if len(history) > 0 else None
    for point in reversed(history):
        if point in selected:
            return point
    return int(idx[0])


# Value に今の値を読み込む
# *****************************************************************************
_last_signature = None

def load_value(scene, obj):
    global _last_signature
    name = scene.ojautil_curve_attribute
    if name == 'NONE' or not name:
        return
    r = selected_values(obj, name)
    if r is None:
        return
    if abs(scene.ojautil_curve_attribute_value - r[1]) > 1e-9:
        scene.ojautil_curve_attribute_value = r[1]

# プルダウンを変えたとき
def on_attribute_changed(self, context):
    load_value(context.scene, context.active_object)

# 選択が変わったとき(編集モードのみ。選択が同じなら何もしない)
@persistent
def on_depsgraph_update(scene, depsgraph):
    global _last_signature
    context = bpy.context
    if context.mode != 'EDIT_CURVES':
        _last_signature = None
        _prev_selection.clear()
        _history.clear()
        return
    obj = context.active_object
    if obj is None or obj.type != 'CURVES':
        return
    name = scene.ojautil_curve_attribute
    if name == 'NONE' or not name:
        return
    idx = selected_point_indices(obj.data)
    signature = (obj.name, len(idx), hash(idx.tobytes()))
    if signature == _last_signature:
        return
    _last_signature = signature
    update_active_point(obj, idx)
    load_value(scene, obj)


# 選択中のポイントに値を設定する。(設定したポイント数, 対象にならなかったオブジェクト名) を返す
def set_selected_points_attribute(objects, name, value):
    count = 0
    skipped = []
    for obj in objects:
        data = obj.data
        attr = data.attributes.get(name)
        if attr is None or not is_target_attribute(attr):
            skipped.append(obj.name)
            continue
        selection = curves_point_selection(data)
        for i, selected in enumerate(selection):
            if selected:
                attr.data[i].value = value
                count += 1
        data.update_tag()
    return count, skipped


class OjaUtil_OT_CurveSetAttribute(bpy.types.Operator):
    bl_idname = "ojautil.curve_set_attribute"
    bl_label = "Set Attribute Selected Points"
    bl_description = "編集中のCurvesの選択中のポイントに、選んだfloatアトリビュートの値を設定する(キーは打たない)"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        if context.mode != 'EDIT_CURVES':
            return False
        return len(get_attribute_names(context.active_object)) > 0

    def execute(self, context):
        scene = context.scene
        name = scene.ojautil_curve_attribute
        if name == 'NONE' or not name:
            self.report({'WARNING'}, "No attribute selected")
            return{'CANCELLED'}
        count, skipped = set_selected_points_attribute(get_edit_objects(context), name, scene.ojautil_curve_attribute_value)
        for area in context.screen.areas:
            area.tag_redraw()
        if count == 0:
            self.report({'WARNING'}, "No points selected")
            return{'CANCELLED'}
        if skipped:
            self.report({'WARNING'}, f"Set {name} on {count} points, skipped (no attribute): {', '.join(skipped)}")
        else:
            self.report({'INFO'}, f"Set {name} = {scene.ojautil_curve_attribute_value:g} on {count} points")
        return{'FINISHED'}


# パネル描画(UI_CurveUtil から呼ぶ)
def draw_attribute_ui(layout, context):
    box = layout.box()
    box.label(text="Point Attribute (Curves)", icon='GROUP_VERTEX')
    if context.active_object is None or context.active_object.type != 'CURVES':
        box.label(text="Curvesを選択してな", icon='INFO')
        return
    if not get_attribute_names(context.active_object):
        box.label(text="Attributesパネルで float / ポイント を作ってな", icon='INFO')
        return
    col = box.column(align=True)
    col.prop(context.scene, "ojautil_curve_attribute", text="")
    col.prop(context.scene, "ojautil_curve_attribute_value", text="Value")
    if context.mode == 'EDIT_CURVES':
        r = selected_values(context.active_object, context.scene.ojautil_curve_attribute)
        if r is None:
            col.label(text="選択なし")
        elif abs(r[3] - r[2]) < 1e-6:
            col.label(text=f"選択 {r[0]}点: {r[1]:g}")
        else:
            col.label(text=f"選択 {r[0]}点: {r[2]:g} 〜 {r[3]:g} / 最後に選んだ点: {r[1]:g}", icon='ERROR')
    col.operator("ojautil.curve_set_attribute", icon='CHECKMARK')


classes = [
    OjaUtil_OT_CurveSetAttribute,
]

def register():
    bpy.types.Scene.ojautil_curve_attribute = bpy.props.EnumProperty(name="Attribute", items=attribute_items, update=on_attribute_changed)
    bpy.types.Scene.ojautil_curve_attribute_value = bpy.props.FloatProperty(name="Value", default=0.0, step=10)
    for cls in classes:
        if not getattr(cls, "is_registered", False):
            bpy.utils.register_class(cls)
    _remove_handler()
    bpy.app.handlers.depsgraph_update_post.append(on_depsgraph_update)

# 再読み込みで関数が入れ替わっても消せるよう、名前で探して消す
def _remove_handler():
    handlers = bpy.app.handlers.depsgraph_update_post
    for h in [h for h in handlers if getattr(h, '__name__', '') == 'on_depsgraph_update' and getattr(h, '__module__', '').endswith('CurveAttribute')]:
        handlers.remove(h)

def unregister():
    _remove_handler()
    for cls in reversed(classes):
        if getattr(cls, "is_registered", False):
            bpy.utils.unregister_class(cls)
    for prop in ("ojautil_curve_attribute", "ojautil_curve_attribute_value"):
        if hasattr(bpy.types.Scene, prop):
            delattr(bpy.types.Scene, prop)
