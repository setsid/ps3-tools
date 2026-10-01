from collections import namedtuple

Group = namedtuple("Group", "key heading blurb")

GROUPS = (
    Group("fixes", "Game fixes",
          "Each one repairs a fault in one game's own files. Nothing else on "
          "the console is touched, and the original is backed up first."),
    Group("tools", "Console tools",
          "Everything else, and everything that only reads."),
)

DEFAULT_GROUP = "tools"

_SCREENS = []


def groups():
    return GROUPS


def group_for(key):
    for group in GROUPS:
        if group.key == key:
            return group
    return None


def group_of(screen_class):
    return group_for(getattr(screen_class, "group", "") or DEFAULT_GROUP)


def _group_index(screen_class):
    key = getattr(screen_class, "group", "") or DEFAULT_GROUP
    for index, group in enumerate(GROUPS):
        if group.key == key:
            return index
    return len(GROUPS)


def register(screen_class):
    for attribute in ("key", "title", "blurb", "tile"):
        if not getattr(screen_class, attribute, ""):
            raise ValueError(
                f"{screen_class.__name__} has no {attribute}; the launcher "
                f"cannot draw a card for it")
    wanted = getattr(screen_class, "group", "") or DEFAULT_GROUP
    if group_for(wanted) is None:
        raise ValueError(
            f"{screen_class.__name__} says it is in the {wanted!r} section, "
            f"which does not exist; the sections are "
            f"{', '.join(group.key for group in GROUPS)}")
    if any(existing.key == screen_class.key for existing in _SCREENS):
        raise ValueError(f"two screens both claim the key "
                         f"{screen_class.key!r}")
    _SCREENS.append(screen_class)
    return screen_class


def screens():
    return sorted(_SCREENS,
                  key=lambda item: (_group_index(item), item.order,
                                    item.title))


def grouped(items=None):
    items = screens() if items is None else list(items)
    out = []
    for group in GROUPS:
        found = [item for item in items if group_of(item) is group]
        if found:
            out.append((group, found))
    return out


def screen_for(key):
    for item in _SCREENS:
        if item.key == key:
            return item
    return None


def clear():
    _SCREENS.clear()
