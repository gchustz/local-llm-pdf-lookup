"""Domain packs: what one kind of library has beyond pages and passages, such as stat blocks or part lists.

The core knows no domain. It asks the pack of the library at four places, and the generic pack, which is this class, adds nothing.
A pack is a module in this folder with a class Pack that overrides what it needs. It must not change what the core does without it."""
import importlib
import pkgutil


class Pack:
    name = "generic"
    title = "Any documents"
    rules = ""  # more rules for the writer, as lines that begin with "- "

    def entities(self, blocks):
        """Things that stand on one page. blocks: the layout blocks of that page. Returns [(kind, name, {field: value}, text, box)]."""
        return []

    def queries(self, question):
        """Other wordings to search for as well, such as an abbreviation written out."""
        return []

    def look_up(self, store, question, docs):
        """Entities that the question asks for by kind, name or field: [(doc, page, text, box)], best first. docs: only these, None for all."""
        return []


def names():
    return ["generic", *sorted(m.name for m in pkgutil.iter_modules(__path__))]


def load(name):
    return importlib.import_module(f"{__name__}.{name}").Pack() if name != "generic" and name in names() else Pack()
