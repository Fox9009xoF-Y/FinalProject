"""保留單獨讀取板南線班表的入口。"""

from .mrt_schedule import load_mrt_schedule, match_trips


def load_bl_schedule(folder):
    return load_mrt_schedule(folder, only=("BL",))
