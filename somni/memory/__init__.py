"""Somni's memory, one module per part. Each builds only on the ones above it (tests/unit/test_layers.py keeps it so).

Helpers
  errors      what Somni raises, and how an error is classified
  constants   names, bounds and patterns
  hashing     canonical JSON, hashes and salts
  clock       time, strength and the forgetting settings
  siblings    the package's optional parts, imported when first used
  files       links refused, atomic writes, bounded appends, locks
  evidence    matching what a claim cites with what a record says
  ranking     stems, BM25, page excerpts

SomniMemory, one class per part
  storage     create, load, verify, segments, transactions
  images      attachments
  transcript  recording, and outcomes from outside
  forgetting  stubs, and records left out for privacy
  claims      checking, replaying and relating claims
  wiki        pages and the vault
  journal     the daily journal
  words       action words
  dreams      checking and committing a pass; failed attempts
  recall      search, recall and the index
  reports     status, metrics, report
  memory      the class put together

On top of a memory
  sessions    who is recording
  recent      what a dream is given to read
  personal    one memory of the user, layered over the project's
  exact       Keen Mind
  passes      a dream pass as the backend receives it
  requests    one handler per backend method
  backend     the serving loop
  cli         the command line
"""
