"""Knowledge graph over call transcripts: people, organisations, projects, and facts.

An LLM reads each transcript and returns entities and facts. They are stored in
``graph.sqlite`` in the state directory, next to the session index, so the
recordings folder is never written. Questions are answered from the graph facts
plus matching transcript lines, with citations back to the call and second.
"""
