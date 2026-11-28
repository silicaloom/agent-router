# OpenAI translation module

Decisions inside `agent_router.translation.openai`, within the approved
architecture. This file is not gated.

- **One body, routing fields.** The canonical request keeps the original
  Anthropic JSON for both paths; its added fields are routing metadata, not a
  second copy of the content. The translation module therefore reads the
  messages and scalar fields from the original body and builds its own OpenAI
  shape, so the two views cannot drift.
- **System prompt.** A string becomes one OpenAI system message. An array of
  text blocks is joined with `"\n\n"` into one system message; non-text blocks
  in `system` are unsupported and produce the same 400 as other unsupported
  content.
- **Text content.** Anthropic text blocks in a message are joined with
  `"\n\n"` into the OpenAI content string. Tool-use and tool-result blocks are
  handled separately below.
- **Tool use.** Each `tool_use` block becomes an entry in the assistant
  message's `tool_calls`, with `id` preserved, the tool name, and
  `arguments` serialized as compact JSON. If an assistant message mixes text
  and tool use, both are sent in the same message, with `content` null when
  there is no text.
- **Tool results.** Anthropic delivers results in a user message. Each
  `tool_result` becomes one OpenAI `tool` message carrying `tool_call_id`
  (the original `tool_use` id) and the joined text content. Tool messages
  precede any plain user text from the same Anthropic message, because OpenAI
  requires tool responses immediately after the tool call. Images or documents
  inside a result return 400 (R35).
- **Tools and choice.** Anthropic `input_schema` maps to OpenAI `parameters`
  unchanged, with `description` copied. `tool_choice` maps `auto` to `auto`,
  `any` to `required`, `{type: tool, name}` to a specific function, and `none`
  to `none`. `disable_parallel_tool_use: true` maps to
  `parallel_tool_calls: false`. An unrecognized choice is dropped rather than
  rejected, so a harmless field never fails the request (R16, R34). `tools`
  is omitted from the body when the request has none.
- **Scalar fields.** `stop_sequences` becomes `stop`, `max_tokens` is passed as
  `max_tokens`, and `temperature`/`top_p` pass through. `n` is always 1.
  Streaming sets `stream_options.include_usage: true`. `metadata`,
  `cache_control`, `thinking`, and `anthropic-beta` are dropped (R33, R34).
- **Responses.** OpenAI `message.content` text becomes one Anthropic `text`
  block when non-empty; `tool_calls` each become a `tool_use` block whose
  `input` is the parsed argument JSON, in the order they arrive. Empty or
  blank arguments become an empty object, which is what a tool without
  parameters needs. Malformed or non-object argument JSON is a translation
  error: the non-streaming request returns 502 `api_error`, and a streamed
  call ends its stream with an Anthropic `error` event once the fragments are
  joined. The error text never repeats the arguments (R37).
- **Finish reasons.** Map `stop` to `end_turn`, `length` to `max_tokens`,
  `tool_calls` to `tool_use`, and `content_filter` to `end_turn` with a logged
  warning. A missing finish reason at a clean stream end is `end_turn` (R30,
  R32).
- **Streaming tool calls.** OpenAI sends tool-call deltas keyed by `index` and
  a stable `id`/name. Allocate one Anthropic content block per tool index in
  first-appearance order, starting after any text block. Emit
  `content_block_start` on the first fragment for that index and
  `input_json_delta` for every argument fragment, empty fragments excluded.
  Tool blocks stay open together until the stream ends, so two interleaved
  calls keep separate indices and every fragment is forwarded as it arrives;
  closing each on the first fragment of the other index would lose the
  interleaved arguments. Close them all in allocation order before
  `message_delta` (R31, R32).
- **Late tool fragments.** A tool block closed by a later text block cannot be
  reopened, so a fragment that arrives for it afterwards would be lost. The
  translator closes the open blocks and ends the stream with an `error` event
  instead of sending a tool input that is silently truncated, which keeps the
  promise that every fragment is forwarded or the stream fails visibly.
- **Blank arguments.** An Anthropic tool with no parameters still streamed a
  tool block, so a stream whose whole argument text is blank has no
  `input_json_delta` and its start event already carries the empty input
  object. Leading whitespace-only fragments are held until a non-blank
  fragment arrives, so invalid partial JSON never reaches the client.
- **Invalid streamed arguments.** The fragments of each tool call are joined
  after its block closes. If the joined text is malformed JSON or not an
  object, the stream ends with an `error` event and no `message_delta` or
  `message_stop`, because the client cannot execute a call with invalid
  input. Closing the blocks first keeps the event sequence well formed.
- **Text streaming.** Open a text block on the first `delta.content`; emit
  `text_delta` per fragment. A text fragment closes every open tool block
  before it continues or opens a text block, because the client cannot read a
  text and tool delta against open blocks at once. If text resumes after tool
  blocks, open a new text block at the next index rather than reopening a
  closed one (R32).
- **Usage.** Map `prompt_tokens`/`completion_tokens` to
  `input_tokens`/`output_tokens`. Report usage in `message_delta` for streams.
  When the upstream omits usage, estimate with `ceil(characters / 4)` for each
  side and mark `usage_estimated` in the log (R33).
- **Estimated characters.** The estimate sums the text characters themselves,
  without the separators the translation inserts, and a streamed output
  estimate also counts the tool-argument fragments because they are output
  tokens too. Each missing side is estimated independently: a partial `usage`
  still fills the other side. The same input estimate answers `count_tokens`
  on this protocol.
- **Response model.** A translated message reports the route's upstream model,
  matching the pass-through path where the upstream's own response body is
  returned.
- **Skipped blocks.** `text`, `tool_use`, and `tool_result` blocks are
  translated. Other block types such as `thinking` are skipped without
  failing; `image`, `document`, and `audio` are rejected with 400 naming the
  type (R35). A media block inside a `tool_result` is rejected the same way.
  `cache_control` inside a text block is never read, so it cannot cause a
  failure (R34).
- **Opening the stream.** `message_start` is yielded before the first upstream
  chunk is awaited, so the client sees the stream open as soon as the upstream
  status is known. Its usage is zero because an OpenAI stream reports counts
  only in its final chunk (R32).
- **Fragment accumulation.** The text block opens on the first non-empty
  `delta.content`, each later fragment becomes one `text_delta`, and the block
  closes before `message_delta`. Empty role-only fragments do not open a
  block, so a completion without text has no content block. A tool block opens
  on its first `delta.tool_calls` fragment with the `id` and name the
  upstream sent there, and its `input` stays the empty object in the start
  event; the client assembles the input from the deltas.
- **Stream usage.** The mutable `Usage` is filled from the final chunk's
  `usage`; at the end of the chunk iterator the estimate fills any missing
  side and `translate_stream` sets the estimated flag. `message_delta` carries
  those final counts, which the service logs after the stream ends (R33, R36).
- **Wire framing stays upstream.** The `[DONE]` sentinel and the SSE line
  framing are OpenAI wire details, so `upstream.openai` consumes them and
  `translate_stream` receives only decoded chunk objects (ADR 0002).
