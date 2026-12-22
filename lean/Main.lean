/-
`news-lean`, the Lean backend's program. Phase 1a has one command:

    news-lean eval < calls.jsonl > answers.jsonl

the single-function driver (docs/LEAN_BACKEND.md, "The single-function driver"), which answers
like `python -m news.eval`.
-/
import News

def usage : String :=
  "usage: news-lean eval < calls.jsonl > answers.jsonl (no other arguments)"

def main (args : List String) : IO UInt32 := do
  match args with
  | ["eval"] => News.Eval.run (← IO.getStdin) (← IO.getStdout) (← IO.getStderr)
  | _ =>
    IO.eprintln usage
    return 2
