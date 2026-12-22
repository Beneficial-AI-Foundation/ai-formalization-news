/-
Written by lean/scripts/gen_tables.py from Python 3.12's Unicode 15.0.0 tables. Do not edit: run the
script, which CI repeats to compare. The script gives the form; News/Unicode.lean decodes it.
-/
namespace News.Unicode.Packed

/-- White space: `str.isspace`, `str.strip`, `str.split` and `\s` of `re`.
8 entries, outside ASCII only. -/
def space : String := "\
  85 a0 1680 2000-200a 2028-2029 202f 205f 3000"

end News.Unicode.Packed
