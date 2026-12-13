# TASK — AI-Powered Document Intelligence System

Source: recruiter assignment "AI Engineer — Project: AI-Powered Document Intelligence System", 5-day deadline.
Part 1 is the assignment text, copied verbatim. Part 2 numbers every requirement in it. Nothing in Part 2 is invented: each row quotes or closely restates a sentence from Part 1.
Slice specs and tests reference these IDs. `scripts/check_contracts.py` fails if an ID here is missing from `docs/traceability.yaml`.

---

## Part 1 — Assignment (verbatim)

**Scenario.** A company receives thousands of business documents daily, financial data including invoices, receipts, scanned PDFs, images, Excel spreadsheets, and CSV files (Pdf pages are apporx 1000 pages). Employees manually extract invoice details, verify financial calculations, and enter the information into internal systems, pdf - pdf cross verification , pdf - excel cross verification. This process is time-consuming and prone to errors. The company wants an AI-powered document intelligence system that automates document processing, extracts structured information, validates results, and makes the data searchable through an API and web interface.

**Task 1 — Document Processing.** Design and implement a system that accepts multiple PDF, JPG, PNG, TIFF, XLSX, XLS, and CSV files. Extract text from digital PDFs, use OCR for scanned documents and images, and parse structured spreadsheet data. Handle multi-page PDFs, multiple sheets, poor image quality, and corrupted files.

**Task 2 — AI Information Extraction.** Extract invoice number, invoice date, supplier name, customer name, subtotal, tax, total, currency, and line items. Return structured JSON and handle missing or uncertain information without inventing values.

**Task 3 — Data Validation.** Implement validation rules to identify missing fields, incorrect numeric values, duplicate invoices, and inconsistencies between subtotal, tax, line items, and total amount. Flag records requiring manual review.

**Task 4 — Backend API.** Build REST APIs for document uploads, processing status, extracted results, document search, manual corrections, and failed-job reprocessing. Use background processing for time-consuming OCR and AI operations.

**Task 5 — Database and Search.** Design a database to store document metadata, extracted text, structured results, validation errors, and processing history. Implement keyword-based filtering and semantic search.

**Task 6 — Frontend.** Build a simple React or Next.js interface where users can upload multiple documents, monitor processing progress, inspect extracted information, review validation errors, correct values, and search previously processed documents.

**Task 7 — Testing and Evaluation.** Write automated tests for document processing, OCR, spreadsheet parsing, AI extraction, validation, API endpoints, and failure scenarios. Evaluate the system using a labeled dataset and report actual extraction accuracy, processing time, document success rate, and failure rate.

**Technology Requirements.** Suggested technologies include React/Next.js, Node.js/NestJS, Python-based OCR tools, pandas/openpyxl, an LLM API, PostgreSQL or MongoDB, Redis/BullMQ, and a vector database. Candidates may choose alternatives and explain their design decisions.

**Deliverables.** Submit within five days:
1. Git repository containing the source code.
2. README and setup instructions.
3. Architecture diagram and database schema.
4. Working backend API and frontend.
5. PDF, image, Excel, and CSV processing pipelines.
6. Automated tests and test results.
7. Evaluation report with actual measured metrics.
8. Recorded walkthrough of the working application.
9. AI prompts and disclosure of AI-assisted development, where applicable.

The candidate should ensure smooth performance, high speed, scalability, reliability, and strong security.

---

## Part 2 — Numbered requirements

ID prefixes: **R** = task requirement, **D** = deliverable, **NF** = non-functional sentence, **SC** = scenario-only item (stated in the scenario, not in Tasks 1–7).

| ID | Req | Source |
|---|---|---|
| R1 | Accept multiple files in PDF, JPG, PNG, TIFF, XLSX, XLS and CSV formats | Task 1 |
| R2 | Extract text from digital PDFs | Task 1 |
| R3 | Use OCR for scanned documents and images | Task 1 |
| R4 | Parse structured spreadsheet data | Task 1 |
| R5 | Handle multi-page PDFs, multiple sheets, poor image quality and corrupted files | Task 1 |
| R6 | Extract invoice number, invoice date, supplier name, customer name, subtotal, tax, total, currency and line items | Task 2 |
| R7 | Return structured JSON | Task 2 |
| R8 | Handle missing or uncertain information without inventing values | Task 2 |
| R9 | Validation rules identify missing fields, incorrect numeric values, duplicate invoices, and inconsistencies between subtotal, tax, line items and total | Task 3 |
| R10 | Flag records requiring manual review | Task 3 |
| R11 | REST APIs for document uploads, processing status, extracted results, document search, manual corrections and failed-job reprocessing | Task 4 |
| R12 | Background processing for time-consuming OCR and AI operations | Task 4 |
| R13 | Database stores document metadata, extracted text, structured results, validation errors and processing history | Task 5 |
| R14 | Keyword-based filtering | Task 5 |
| R15 | Semantic search | Task 5 |
| R16 | Frontend: upload multiple documents | Task 6 |
| R17 | Frontend: monitor processing progress | Task 6 |
| R18 | Frontend: inspect extracted information | Task 6 |
| R19 | Frontend: review validation errors | Task 6 |
| R20 | Frontend: correct values | Task 6 |
| R21 | Frontend: search previously processed documents | Task 6 |
| R22 | Automated tests for document processing, OCR, spreadsheet parsing, AI extraction, validation, API endpoints and failure scenarios | Task 7 |
| R23 | Evaluate on a labeled dataset; report actual extraction accuracy, processing time, document success rate and failure rate | Task 7 |
| D1 | Git repository containing the source code | Deliverables |
| D2 | README and setup instructions | Deliverables |
| D3 | Architecture diagram and database schema | Deliverables |
| D4 | Working backend API and frontend | Deliverables |
| D5 | PDF, image, Excel and CSV processing pipelines | Deliverables |
| D6 | Automated tests and test results | Deliverables |
| D7 | Evaluation report with actual measured metrics | Deliverables |
| D8 | Recorded walkthrough of the working application | Deliverables |
| D9 | AI prompts and disclosure of AI-assisted development | Deliverables |
| NF1 | Smooth performance, high speed, scalability, reliability and strong security | Closing sentence |
| SC1 | Handle PDFs of approximately 1000 pages | Scenario |
| SC2 | PDF-to-PDF cross verification | Scenario |
| SC3 | PDF-to-Excel cross verification | Scenario |

Notes:
- 23 task requirements, 9 deliverables, 1 non-functional, 3 scenario-only. SC2/SC3 are not in Tasks 1–7; they are scheduled last (stretch) in `docs/traceability.yaml`.
- "Technology Requirements" is a suggestion list; our choices and reasons live in `docs/decisions.md`.
