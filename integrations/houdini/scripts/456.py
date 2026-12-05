# Runs when Houdini starts: put the "Render Farm" shelf into the current shelf set once.
try:
    import hou
    shelf = hou.shelves.shelves().get("render_farm")
    if shelf is not None:
        for ss in hou.shelves.shelfSets().values():
            if shelf not in ss.shelves() and ss.name() in ("shelf_set_1", "shelf_set_2"):
                ss.setShelves(tuple(ss.shelves()) + (shelf,))
                break
except Exception:
    pass
