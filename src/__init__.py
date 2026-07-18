"""text-to-sql-agent: natural language to SQL, done safely.

Public surface:
    from src.schema import introspect, SchemaInfo
    from src.guards import validate_and_fix, GuardConfig, GuardResult
    from src.agent import TextToSQLAgent, AgentResult
    from src.feedback import FeedbackStore
    from src.executor import QueryExecutor
    from src.llm import LLM, get_client
"""

__version__ = "0.1.0"
