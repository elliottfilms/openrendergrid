# Run with hython: builds ~/.farm/houdini/otls/farm_submit.hda (the "Farm Submit" ROP-category node).
import hou, os, sys
out = os.path.expanduser("~/.farm/houdini/otls/farm_submit.hda")
if os.path.exists(out): os.remove(out)
net = hou.node("/out")
sub = net.createNode("subnet", "farm_submit_tmp")
hda = sub.createDigitalAsset(name="farm_submit", hda_file_name=out, description="Farm Submit", min_num_inputs=0, max_num_inputs=0, ignore_external_references=True)
d = hda.type().definition()

CB = lambda code: dict(script_callback=code, script_callback_language=hou.scriptLanguage.Python)
g = hou.ParmTemplateGroup()

def btn(name, label, code, join=False):
    t = hou.ButtonParmTemplate(name, label, **CB(code)); t.setJoinWithNext(join); return t

g.append(btn("send", "Send to Farm", "import farmtools; farmtools.send(kwargs['node'])", True))
g.append(btn("opendash", "Open Dashboard", "import farmtools; farmtools.open_dashboard()"))
g.append(hou.SeparatorParmTemplate("sep0"))

rop = hou.StringParmTemplate("rop", "Render Node", 1, string_type=hou.stringParmType.NodeReference,
                             help="The render node to run on the farm, e.g. /out/karma1 or a render node in /stage.")
g.append(rop)
g.append(hou.StringParmTemplate("jobname", "Job Name", 1, default_value=("${HIPNAME}",)))

rm = hou.MenuParmTemplate("rangemode", "Frame Range", ("rop", "playbar", "custom"), ("Use the render node", "Scene playbar", "Custom"), default_value=0)
g.append(rm)
rng = hou.FloatParmTemplate("range", "Start / End / Step", 3, default_value=(1, 240, 1), min=1, max=1000)
rng.setConditional(hou.parmCondType.DisableWhen, "{ rangemode != 2 }")
g.append(rng)
g.append(hou.IntParmTemplate("chunk", "Frames per Task", 1, default_value=(1,), min=1, max=50, min_is_strict=True,
                             help="Small tasks balance best across machines. 1 is a good default."))

g.append(hou.SeparatorParmTemplate("sep1"))
g.append(hou.StringParmTemplate("outdir", "Output Folder", 1, string_type=hou.stringParmType.FileReference, file_type=hou.fileType.Directory,
                                help="Where finished frames go. Leave empty to use the render node's own output."))
g.append(hou.StringParmTemplate("outname", "File Name", 1, default_value=("${HIPNAME}_${OS}.$F4.exr",),
                                help="Needs a frame number such as $F4 or every frame overwrites the same file. $HIPNAME and $OS are expanded for you."))
g.append(hou.SeparatorParmTemplate("sep2"))

hfs = hou.StringParmTemplate("hfs", "Houdini Version", 1, default_value=("auto",),
                             menu_items=(), menu_type=hou.menuType.StringReplace,
                             item_generator_script="import farmtools\nreturn farmtools.hfs_menu()", item_generator_script_language=hou.scriptLanguage.Python)
g.append(hfs)
g.append(hou.IntParmTemplate("priority", "Priority", 1, default_value=(50,), min=0, max=100))
g.append(hou.ToggleParmTemplate("lowprio", "Low CPU Priority", default_value=False, help="Off by default: you usually render on your own machines."))
g.append(hou.ToggleParmTemplate("paused", "Submit Paused", default_value=False))
g.append(hou.ToggleParmTemplate("snapshot", "Send a Saved Copy of This Scene", default_value=True,
                                help="Keeps a versioned copy (name_farm_v001.hip) next to your scene, so you can keep working while it renders."))
g.append(hou.SeparatorParmTemplate("sep3"))
last = hou.StringParmTemplate("lastjob", "Last Job", 1); last.setConditional(hou.parmCondType.DisableWhen, "{ 1 == 1 }"); g.append(last)
g.append(hou.LabelParmTemplate("lbl", "Machines", column_labels=("Release stops the farm workers on every signed-in machine so they are free for others. Nothing is logged out.",)))
g.append(btn("release", "Release All Machines", "import farmtools; farmtools.release_all()", True))
g.append(btn("rejoin", "Rejoin Machines", "import farmtools; farmtools.rejoin_all()"))
d.setParmTemplateGroup(g)
d.setComment("Send a render to the home-folder render farm.")
d.setIcon("ROP_geometry")
d.setExtraInfo("")
d.save(out)
hda.destroy()
hou.hda.installFile(out)
print("built", out, hou.nodeType(hou.ropNodeTypeCategory(), "farm_submit"))
