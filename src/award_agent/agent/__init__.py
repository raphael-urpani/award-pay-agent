"""The end-to-end agent (docs/design/agent.md; decisions 36-42).

A fixed pipeline run by code: documents -> extraction -> parse -> checks
C1-C8 -> questions to the user -> engine -> verdict -> explanation. The LLM
only extracts and explains; it never does pay maths, supplies a rate or
decides a verdict.
"""
