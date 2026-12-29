/-
Keys and cookie values (D69). The hourly job's log is public and its files are published, so the value of a
key or of a cookie is a `Secret`, which cannot be shown or read by an oversight. What the program decides
by is a key's state, never its value; and a request names the account whose key it needs, not the key.
-/
import News.Unicode

namespace News.Net

/-- A text that must not be shown. It has no `Repr`, no `ToString` and no comparison, and a type that holds
one can derive none. This stops slips, not intent: `cases` opens a `Secret` like any structure. -/
structure Secret where
  private mk ::
  private value : String

def Secret.ofText (text : String) : Secret := ⟨text⟩

/-- The text itself, for two uses only: the header made of it, which is handed to `curl` (3d), and the
search of the run's files and log (5j). `tests/test_lean_net.py` lists the modules that may name it. -/
def Secret.reveal (s : Secret) : String := s.value

/-- The environment variables that hold a credential (`CREDENTIALS` in `news/record.py`). -/
inductive Credential where
  | anthropicKey | anthropicToken | openrouterKey | zulipEmail | zulipKey | githubToken
  deriving DecidableEq, Repr

/-- All of them, in Python's order. -/
def Credential.all : List Credential :=
  [.anthropicKey, .anthropicToken, .openrouterKey, .zulipEmail, .zulipKey, .githubToken]

def Credential.variable : Credential → String
  | .anthropicKey => "ANTHROPIC_API_KEY"
  | .anthropicToken => "ANTHROPIC_AUTH_TOKEN"
  | .openrouterKey => "OPENROUTER_API_KEY"
  | .zulipEmail => "ZULIP_EMAIL"
  | .zulipKey => "ZULIP_API_KEY"
  | .githubToken => "GITHUB_TOKEN"

/-- What is known of a credential without its value, in the words of `bundle.json`. -/
inductive KeyState where
  | absent | empty | blank | set
  deriving DecidableEq, Repr

def KeyState.name : KeyState → String
  | .absent => "absent"
  | .empty => "empty"
  | .blank => "blank"
  | .set => "set"

/-- `_credential_state`: a text of white space only is `blank`, white space as `str.strip` takes it. -/
def KeyState.of : Option String → KeyState
  | none => .absent
  | some "" => .empty
  | some text => if text.all Unicode.isSpace then .blank else .set

/-- Whether Python takes the variable for true (`if token:`): a blank one counts. -/
def KeyState.truthy : KeyState → Bool
  | .absent | .empty => false
  | .blank | .set => true

/-- The run's credentials, for the few that need their values. -/
structure Keys where
  value : Credential → Option Secret

def Keys.state (keys : Keys) (c : Credential) : KeyState := .of ((keys.value c).map (·.value))

/-- Whose key a request needs. -/
inductive Account where
  | github | zulip | anthropic | openrouter
  deriving DecidableEq, Repr

/-- How a request signs in, as a recording names it. -/
inductive AuthKind where
  | basic | bearer
  deriving DecidableEq, Repr

def AuthKind.name : AuthKind → String
  | .basic => "basic"
  | .bearer => "bearer"

/-- The sign-in for an account when the credentials are in these states; `none` when there is no key to use.
A blank key counts for GitHub (`github_headers`) and Zulip, and not for Claude (`api_route`). -/
def Account.kind (keys : Credential → KeyState) : Account → Option AuthKind
  | .github => if (keys .githubToken).truthy then some .bearer else none
  | .zulip => if (keys .zulipEmail).truthy && (keys .zulipKey).truthy then some .basic else none
  | .anthropic => if keys .anthropicKey == .set then some .bearer else none
  | .openrouter => if keys .openrouterKey == .set then some .bearer else none

end News.Net
