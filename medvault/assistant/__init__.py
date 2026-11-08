"""The assistant: a local tool-calling model that works the viewer (see
docs/superpowers/specs/2026-11-08-assistant-tools-design.md).

  catalog  - what scans and mapped structures there are, structure lookup and metrics
  lesions  - abnormality finding with TotalSegmentator's lesion tasks, saved as measurements
  tools    - the tools the model may call, each returning {text, ops, data}
  agent    - the Ollama tool-calling loop and the stored conversation
  api      - /api/assistant/*
"""
