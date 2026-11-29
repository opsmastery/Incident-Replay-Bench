"""Incident lab (ADR 0005): pack-creation tooling that acts on a live demo stack.

Operator-side only. The agent-facing server (``bench serve``) must never import this
package (ADR 0006, IRB-702), and nothing here runs during a replay (invariant 3).
"""
