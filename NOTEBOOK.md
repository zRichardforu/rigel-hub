# Rigel Notebook

Notebook opens from the shared authenticated Hub navigation. It uses the same service and port as Chat, Work and Library; port8084 is not required. Create a notebook, add Library files, upload through Library, select a folder, or paste immutable text. Sources keep exact Library versions. Check source state before asking a question. Empty source selection means all active sources in this notebook, never the entire Library.

Desktop uses Sources, Conversation and Study panels. Small screens use Sources/Conversation/Study tabs. Model selection uses readable catalog identities and a locally remembered selection. Questions default to source-only answers. General knowledge supplementation is an explicit checkbox; no implicit web research occurs. Search passages works without inference. The retrieval inspector is optional and contains evidence/metrics, not private reasoning.

Generation persists independently from the browser. Waiting means inference resources are occupied. Cancel generation stops the active task or removes queued work. After a restart, pending requests can proceed; an interrupted in-flight generation is marked interrupted rather than replayed. Re-submit interrupted generation explicitly.

Study tools include guides, two summary lengths, glossaries, outlines, comparisons, timelines, practice questions, Q&A, flashcards and quizzes. Flashcards and quizzes require valid structured output and evidence IDs. Failed/truncated JSON is not saved as a working study tool. Flashcard flipping/navigation and quiz scoring run locally in the browser. Saved materials reopen with the notebook, export via existing verified PDF/DOCX adapters or Markdown/CSV, and can be saved to Library. PDF glyph availability remains subject to the existing adapter/fonts.

Source removal stops new retrieval but keeps citations resolvable. Updating a source to the latest file version is explicit. Duplication copies the active source collection only; it does not pretend to fork conversation or study history. Notebook deletion requires name confirmation. References used by external evidence remain retained. See CITATIONS.md and INDEX_STORAGE.md.
