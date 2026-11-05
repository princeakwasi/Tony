from jarvis.memory import MemoryStore
from jarvis.memory.extractor import parse_json_object


def test_fact_dedupe_updates_instead_of_inserting(memory):
    a, created_a = memory.upsert_fact("User prefers Python for scripting.")
    b, created_b = memory.upsert_fact("User prefers python for scripting")
    assert created_a and not created_b and a == b
    assert len(memory.list_facts()) == 1


def test_relevant_facts(memory):
    memory.upsert_fact("User works as a nurse in Accra.")
    memory.upsert_fact("User prefers Python for scripting.")
    top = memory.relevant_facts("what programming language should I use for scripting", k=1)
    assert top and "Python" in top[0]["text"]


def test_facts_keyword_fallback_without_embedder():
    m = MemoryStore(":memory:")
    m.upsert_fact("User's dog is called Bingo.")
    assert m.relevant_facts("what is my dog called")[0]["text"].startswith("User's dog")


def test_message_search_and_persistence(tmp_path, embedder):
    db = tmp_path / "j.db"
    m = MemoryStore(db, embedder)
    sid = m.new_session()
    m.add_message(sid, "user", "Let's plan the startup idea for a farm marketplace")
    m.add_message(sid, "assistant", "Sure, start with suppliers")
    m.close()
    m2 = MemoryStore(db, embedder)  # survives restart
    hits = m2.search_messages("startup marketplace")
    assert hits and "farm" in hits[0]["content"]


def test_notes(memory):
    nid = memory.add_note("call the bank monday", "finance")
    assert memory.search_notes("bank")[0]["id"] == nid
    assert memory.search_notes("finance")
    assert memory.delete_note(nid) and not memory.search_notes("bank")


def test_parse_json_object_handles_fences_and_noise():
    assert parse_json_object('Sure!\n```json\n{"facts": ["a"]}\n```') == {"facts": ["a"]}
    assert parse_json_object('noise {"facts": []} trailing') == {"facts": []}
    assert parse_json_object("no json here") is None
