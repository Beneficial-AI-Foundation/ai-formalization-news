/-
The Lean backend of the news pipeline (issue #18): the library `News`, run by `news-lean`.
docs/LEAN_BACKEND.md says what it must match; docs/IMPLEMENTATION_NOTES.md (D59 onward) why it is
built as it is.

The modules are in a block for each topic: a new one goes at the end of its topic's (D66).
-/
-- driver
import News.Eval.Registry
import News.Eval.Driver

-- json
import News.Json.Raw
import News.Json.Read
import News.Json.Policy
import News.Json.Write
import News.Json.Float
import News.Json.Loose
import News.Json.Value
import News.Json.Lex
import News.Json.Encoding
import News.Json.Loads

-- links
import News.Url.Join
import News.Links

-- text
import News.Unicode
import News.Text.TitleStarts
import News.Text.Title
import News.Text.Truncate
import News.Text.Quote
import News.Text.ShownUrl

-- hash
import News.Hash.Words
import News.Hash.Sha1
import News.Hash.Sha256

-- dates
import News.Dates.Calendar
import News.Dates.Instant
import News.Dates.Iso

-- items
import News.Items.Fields
import News.Items.Item
import News.Items.Order

-- network
import News.Net.Secret
import News.Net.Time
import News.Net.Transport
import News.Net.Real
