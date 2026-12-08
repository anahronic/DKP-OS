# Third-Party Licenses

## Bundled software components

| Component | License | Use |
| --- | --- | --- |
| FastAPI | MIT | REST API framework |
| Starlette | BSD-3-Clause | ASGI foundation (transitive) |
| Uvicorn | BSD-3-Clause | ASGI server |
| Pydantic | MIT | request models / validation |
| NetworkX | BSD-3-Clause | legal knowledge graph, causal DAGs |
| cryptography (Apache-2.0 / BSD-3-Clause dual) | Apache-2.0 OR BSD-3-Clause | AES-256-GCM case vault, HKDF |
| pypdf | BSD-3-Clause | PDF text extraction fallback |
| pytest | MIT | test suite |
| httpx | BSD-3-Clause | E2E HTTP tests |

All licenses are permissive and compatible with the MIT license of DKP
Court. Full texts are distributed with the packages (PyPI).

## Bundled data components

| Data | Source | Terms |
| --- | --- | --- |
| Knesset open-data register CSVs (kns_* tables) | Knesset National Legislation Database open-data pipelines, mirrored by production.oknesset.org (snapshot 2020-02-05) | official open data; public redistribution |
| Law PDFs (חוק בתי המשפט [נוסח משולב] 1984; פקודת הראיות 1971) | fs.knesset.gov.il official publications (Reshumot) | official publications of the State of Israel, public |
| Dikenocracy protocol corpus (DKP-0..DKP-8) | github.com/anahronic/World (commit aad3e86) | repository LICENSE (see SHA256SUMS.txt, edition hashes verified) |
| Verified facts JSON (il_facts.json) | curated by this project; every fact carries its own sources | project content (MIT) |

No paywalled, confidential or non-redistributable legal materials are
bundled (ТЗ §32). No secrets or personal data are included.
