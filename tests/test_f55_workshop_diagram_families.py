"""F55 (C05): Workshop diagram validation for sequenceDiagram, stateDiagram, erDiagram, and mindmap."""

from __future__ import annotations

import pytest

from agents.core.routers import workshop_studio as route
from agents.core.workshop_studio import WorkshopStudioError


def test_validate_generated_content_accepts_expanded_mermaid_families_and_rejects_prose():
    route._validate_generated_content(
        "sequenceDiagram\n  participant UI as Browser\n  UI->>Hub: POST /chat\n  Hub-->>UI: 200 OK",
        "diagram",
    )
    route._validate_generated_content(
        "stateDiagram-v2\n  [*] --> Idle\n  Idle --> Active : start\n  Active --> [*]",
        "diagram",
    )
    route._validate_generated_content(
        "erDiagram\n  BOARD ||--o{ CARD : contains\n  BOARD {\n    string id PK\n  }",
        "diagram",
    )
    route._validate_generated_content(
        "mindmap\n  root((Nerva))\n    Local First\n      SQLite\n    Visual Workshop",
        "diagram",
    )
    with pytest.raises(WorkshopStudioError, match="invalid_diagram_output"):
        route._validate_generated_content("This is plain prose, not a diagram.", "diagram")
