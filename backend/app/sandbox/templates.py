"""Starter templates for empty projects (FR-P3). Small, valid, with a passing test where it makes sense."""

from __future__ import annotations

GITIGNORE_PY = """__pycache__/
*.py[cod]
.venv/
.pytest_cache/
.ruff_cache/
.mypy_cache/
dist/
build/
*.egg-info/
.env
"""

GITIGNORE_NODE = """node_modules/
.next/
out/
dist/
coverage/
.env*
*.tsbuildinfo
next-env.d.ts
"""

TEMPLATES: dict[str, dict[str, str]] = {
    "blank": {
        "README.md": "# New project\n\nDescribe what this project does.\n",
        ".gitignore": GITIGNORE_PY + GITIGNORE_NODE,
    },
    "pylib": {
        "README.md": "# mylib\n\nA small Python library.\n",
        ".gitignore": GITIGNORE_PY,
        "pyproject.toml": """[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "mylib"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = []

[project.optional-dependencies]
dev = ["pytest", "ruff"]

[tool.setuptools.packages.find]
where = ["src"]

[tool.ruff]
line-length = 100
""",
        "src/mylib/__init__.py": '"""mylib."""\n\n\ndef add(a: int, b: int) -> int:\n    return a + b\n',
        "tests/test_mylib.py": "from mylib import add\n\n\ndef test_add() -> None:\n    assert add(2, 3) == 5\n",
    },
    "fastapi": {
        "README.md": "# api\n\nA FastAPI service.\n\nRun: `uvicorn app.main:app --reload`\n",
        ".gitignore": GITIGNORE_PY,
        "pyproject.toml": """[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "api"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = ["fastapi", "uvicorn[standard]"]

[project.optional-dependencies]
dev = ["pytest", "httpx", "ruff"]

[tool.setuptools.packages.find]
include = ["app*"]

[tool.ruff]
line-length = 100
""",
        "app/__init__.py": "",
        "app/main.py": 'from fastapi import FastAPI\n\napp = FastAPI(title="api")\n\n\n@app.get("/health")\ndef health() -> dict[str, str]:\n    return {"status": "ok"}\n',
        "tests/test_health.py": 'from fastapi.testclient import TestClient\n\nfrom app.main import app\n\n\ndef test_health() -> None:\n    r = TestClient(app).get("/health")\n    assert r.status_code == 200\n    assert r.json() == {"status": "ok"}\n',
    },
    "nextjs": {
        "README.md": "# web\n\nA Next.js app (App Router, TypeScript).\n\nRun: `npm install && npm run dev`\n",
        ".gitignore": GITIGNORE_NODE,
        "package.json": """{
  "name": "web",
  "version": "0.1.0",
  "private": true,
  "scripts": {
    "dev": "next dev",
    "build": "next build",
    "start": "next start",
    "typecheck": "tsc --noEmit"
  },
  "dependencies": {
    "next": "latest",
    "react": "latest",
    "react-dom": "latest"
  },
  "devDependencies": {
    "@types/node": "latest",
    "@types/react": "latest",
    "typescript": "latest"
  }
}
""",
        "tsconfig.json": """{
  "compilerOptions": {
    "target": "ES2022",
    "lib": ["dom", "dom.iterable", "esnext"],
    "strict": true,
    "noEmit": true,
    "module": "esnext",
    "moduleResolution": "bundler",
    "jsx": "react-jsx",
    "skipLibCheck": true,
    "isolatedModules": true,
    "plugins": [{ "name": "next" }]
  },
  "include": ["**/*.ts", "**/*.tsx"],
  "exclude": ["node_modules"]
}
""",
        "app/layout.tsx": 'export const metadata = { title: "web" };\n\nexport default function RootLayout({ children }: { children: React.ReactNode }) {\n  return (\n    <html lang="en">\n      <body>{children}</body>\n    </html>\n  );\n}\n',
        "app/page.tsx": "export default function Page() {\n  return <main>Hello</main>;\n}\n",
    },
}
