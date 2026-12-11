"""Фейковые сущности для тестов."""
from models import Entity


def course(cid=1, name="CSCI 341 — Database Systems", **extra):
    data = {"fullname": name, "shortname": "CSCI 341", "visible": 1, "lastaccess": 1000}
    data.update(extra)
    return Entity(f"course:{cid}", "course", "courses", cid, name, f"https://m/course/view.php?id={cid}", data)


def grade(gid=10, cid=1, raw=None, fmt="-", feedback="", **extra):
    data = {"itemname": "Assignment 3", "itemmodule": "assign", "cmid": 77, "graderaw": raw,
            "gradeformatted": fmt, "grademin": 0, "grademax": 100, "feedback": feedback,
            "weightformatted": "10.00 %", "gradedategraded": None}
    data.update(extra)
    return Entity(f"grade:{gid}", "grade", f"grades:{cid}", cid, "Assignment 3",
                  "https://m/mod/assign/view.php?id=77", data)


def module(cmid=5, cid=1, name="Lecture 1", **extra):
    data = {"name": name, "modname": "resource", "visible": 1, "uservisible": True, "visibleoncoursepage": 1,
            "section_id": 100, "section_name": "Week 1", "description": "", "dates": []}
    data.update(extra)
    return Entity(f"module:{cmid}", "module", f"contents:{cid}", cid, name,
                  f"https://m/mod/resource/view.php?id={cmid}", data)


def file(cmid=5, cid=1, name="lecture1.pdf", size=1000, tm=111, **extra):
    data = {"filename": name, "filepath": "/", "filesize": size, "timemodified": tm,
            "module": "Lecture 1", "mimetype": "application/pdf"}
    data.update(extra)
    return Entity(f"file:{cmid}:/{name}", "file", f"contents:{cid}", cid, name,
                  f"https://m/pluginfile.php/1/mod_resource/content/1/{name}", data)


def snap(*entities):
    return {e.key: e for e in entities}


def scopes(*entities):
    return {e.scope for e in entities}
