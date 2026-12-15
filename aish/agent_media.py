"""Media, document, recording, report, recall, and cached-output handlers for Agent.

Extracted from `agent.py` so PDF/OCR conversion, image fetching/storage,
video/audio frame extraction, cached-output paging, report PDF export,
and knowledge/entity recall live in a focused module.
"""

from __future__ import annotations

import dataclasses
import hashlib
import re
import urllib.error
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from . import documents, provenance, recordings


def read_tool_output(agent: Any, args: dict) -> str:
    """Page a cached tool output (#192). Served from the content-addressed
    store, so THE WRAPPER NEVER RE-RUNS — for a nondeterministic or
    mutating tool a re-run is a different result or a second side effect,
    not merely slower."""
    from . import agent as _agent

    key = str(args.get("continuation", "") or "").strip()
    try:
        page = int(args.get("page", 2) or 2)
    except (TypeError, ValueError):
        page = 2
    (head, tail), _ = agent._output_caps()
    text = _agent.tool_plugins.read_continuation(key, agent.tool_output_dir, page, head, tail)
    if text is None:
        return _agent.tools.ToolOutcome(
            f"ERROR: no cached output for continuation={key!r}. It may have "
            "been evicted from the cache. Re-run the tool that produced it "
            "if you still need the rest — and do NOT substitute another "
            "source without saying so.",
            status=_agent.tools.STATUS_FAILED,
            verdict_by=_agent.tools.VERDICT_EXCEPTION,
            error="unknown_continuation",
        )
    if text == "":
        return _agent.tools.ToolOutcome(
            f"[aish: page {page} is past the end of this output — you have "
            "read all of it.]",
            status=_agent.tools.STATUS_OK,
            verdict_by=_agent.tools.VERDICT_EXIT_CODE,
            page=page,
            source="cache",
            continuation=key,
        )
    more = (
        f"\n\n[aish: continue with read_tool_output(continuation=\"{key}\", "
        f"page={page + 1}) if you have not reached the end.]"
    )
    return _agent.tools.ToolOutcome(
        text + more,
        status=_agent.tools.STATUS_OK,
        verdict_by=_agent.tools.VERDICT_EXIT_CODE,
        page=page,
        source="cache",
        continuation=key,
        bytes=len(text),
    )


def recall_marked(agent: Any, query: str, name: str | None) -> str:
    """Serve a recall, noting at the read whether it rendered a line aish
    read elsewhere — the banner `entities` puts above every such line is
    the evidence, and the taint is committed after the batch from it,
    exactly as `_read_skill` records a third-party read."""
    from . import agent as _agent

    served = _agent.provenance.disarm_markers(agent._recall(query, name))
    key = (query, (name or "").strip())
    read_outside = (
        _agent.entities.READ_SOMEWHERE_NOTE in served
        or _agent.SessionLog.ARCHIVE_OUTSIDE_NOTE in served
    )
    agent._entity_recall_reads[key] = (
        agent._entity_recall_reads.get(key, False)
        or read_outside
        or agent._recall_archive_outside.get(key, False)
    )
    return served


def entity_scorer(agent: Any) -> Callable | None:
    """Similarity over entity identity lines, in its own cache file for
    the reason `_tool_scorer` gives; None when no real index is wired."""
    from . import agent as _agent

    if agent._entity_index is None:
        sibling = getattr(agent.semantic, "sibling", None)
        if not callable(sibling):
            return None
        agent._entity_index = sibling(_agent.entities.EMBEDDINGS_FILE)
    index = agent._entity_index

    def scores(query: str, entries: list) -> dict | None:
        try:
            return index.scores(query, entries)
        except Exception as exc:  # noqa: BLE001 — the lexical floor must hold (L2)
            index.error = str(exc) or exc.__class__.__name__
            return None

    return scores


def recall_entities(agent: Any, query: str, name: str | None) -> str:
    """The new kinds' half of recall (slice 2): one file by name, or a
    ranked section. "" when there is nothing to add, so a corpus with no
    entity files answers exactly as before."""
    from . import agent as _agent

    if name:
        entity = _agent.entities.find(name)
        return _agent.entities.detail(entity)[: _agent.skills.RECALL_DETAIL_CHARS] if entity else ""
    found = _agent.entities.all_entities()
    if not found:
        return ""
    lines = _agent.entities.ranked_lines(found, query, agent._entity_scorer())
    if not lines:
        return ""
    return (
        "\nFiles on people, organisations, accounts and interests (best first; "
        "call recall with name=\"<kind>:<name>\" for one whole):\n"
        + "\n".join(lines)
    )


def recall(agent: Any, query: str, name: str | None) -> str:
    from . import agent as _agent

    if name:
        kind = name.partition(":")[0].strip()
        if kind in _agent.entities.KIND_DIRS:
            return agent._recall_entities(query, name) or (
                f"ERROR: no file named {name!r}. Use a name from a recall result."
            )
        found = agent._recall_knowledge(query, name)
        if found.startswith("ERROR: nothing named"):
            return agent._recall_entities(query, name) or found
        return found
    found = agent._recall_knowledge(query, None)
    extra = agent._recall_entities(query, None)
    if not extra:
        return found
    if found.startswith("Nothing saved matches"):
        found = "No skill or memory" + found[len("Nothing saved"):]
    return found + "\n" + extra


def recall_knowledge(agent: Any, query: str, name: str | None) -> str:
    from . import agent as _agent

    semantic = agent.semantic.scores if agent.semantic is not None else None
    if not agent.task_from_owner:
        return (
            _agent.skills.recall_text(
                agent.cwd, agent.lessons_path, query, name=name, semantic=semantic
            )
            + "\n\n(Past-session archive search is unavailable in automated "
            "sessions — only saved skills and memory were searched. Do not "
            "retry with session names.)"
        )
    if agent.state_dir is None:
        return _agent.skills.recall_text(
            agent.cwd, agent.lessons_path, query, name=name, semantic=semantic
        )
    state_dir = Path(agent.state_dir)
    exclude: set = set()
    if agent.current_session is not None:
        exclude.add(Path(agent.current_session()))
    key = (query, (name or "").strip())
    matched_paths: list[Path] = []
    archive_outside = False

    def _detail(session: str, q: str) -> str:
        nonlocal archive_outside
        target = state_dir / session
        if target.is_file() and _agent.SessionLog.session_has_outside_content(target):
            archive_outside = True
        return _agent.SessionLog.search_excerpts(state_dir, q, session=session)

    import inspect

    recall_fn = _agent.SessionLog.recall_sessions
    try:
        accepts_on_paths = "on_paths" in inspect.signature(recall_fn).parameters
    except (TypeError, ValueError):
        accepts_on_paths = False

    def _sessions_search(q: str) -> str:
        if accepts_on_paths:
            return recall_fn(state_dir, q, exclude=exclude, on_paths=matched_paths.extend)
        return recall_fn(state_dir, q, exclude=exclude)

    result = _agent.skills.recall_text(
        agent.cwd,
        agent.lessons_path,
        query,
        name=name,
        sessions_search=_sessions_search,
        session_detail=_detail,
        semantic=semantic,
    )
    if archive_outside or (
        matched_paths
        and any(_agent.SessionLog.session_has_outside_content(p) for p in matched_paths)
    ):
        agent._recall_archive_outside[key] = True
        banner = _agent.SessionLog.ARCHIVE_OUTSIDE_NOTE
        if banner not in result:
            result = banner + result
    return result


def show_video(url: str, caption: str) -> str:
    """Put a playable video in the answer."""
    from . import agent as _agent

    url = _agent.web.strip_tracking(url.strip())
    if not url:
        return "ERROR: show_video needs a video url."
    if not _agent.web.video_id(url):
        return (
            f"ERROR: {url!r} is not a video the app can play. It plays YouTube "
            "links (youtube.com/watch?v=…, youtu.be/…, youtube.com/shorts/…). "
            "A link to a page ABOUT a video, a channel, or a playlist is not a "
            "video. Use web_search to find the video itself."
        )
    label = re.sub(r"\s+", " ", caption).replace("[", "").replace("]", "").strip()
    return (
        "Video ready. Include this line in your answer EXACTLY as written "
        f"(do not alter the link):\n\n[{label or 'Watch'}]({url})"
    )


def make_report(agent: Any, title: str, markdown_text: str) -> str:
    """Render a document the model composed to PDF and hand back its file line."""
    from . import agent as _agent

    title = re.sub(r"\s+", " ", title).strip()
    if not markdown_text.strip():
        return "ERROR: make_report needs the document's markdown."
    try:
        data, not_embedded = _agent.export.render_report_pdf(
            markdown_text, title or "Report", agent.workspace_roots()
        )
    except Exception as exc:  # noqa: BLE001 — the renderer's failure, said to the model
        return f"ERROR: the PDF could not be rendered ({exc})."
    try:
        path = _agent._report_path(agent.scratch_dir, title, data)
        while not path.exists() and not _agent.atomic_write.publish(
            path, data, keep_existing=True
        ):
            path = _agent._report_path(agent.scratch_dir, title, data)
    except OSError as exc:
        return f"ERROR: could not save the report ({exc})."
    line = f"[{path.name}]({path})"
    agent._reports_made.append(line)
    lines = [
        f"Report saved ({_agent.documents.page_count(path)} page(s), "
        f"{max(1, len(data) // 1024)} KB). "
        + (
            "The user sees this line as the file's path and opens it from there. "
            if _agent.take_surface(agent.base_context)[0] == "cli"
            else "The user taps this line to preview the PDF, then save or share it. "
        )
        + "Include it in your answer EXACTLY as written:",
        "",
        line,
    ]
    if not_embedded:
        lines += ["", "These pictures are NOT in the PDF — each became a link instead:"]
        lines += [f"- {src} — {reason}" for src, reason in not_embedded]
        lines.append(
            "To include one, call show_image on it, put the path it returns in "
            "the markdown, and call make_report again."
        )
    return "\n".join(lines)


def show_image(agent: Any, source: str, caption: str) -> str:
    """Fetch or adopt an image, store it, and hand back the markdown line."""
    from . import agent as _agent

    source = source.strip()
    if not source:
        return "ERROR: show_image needs a source (an image URL or a local path)."
    if source.lower().startswith(("http://", "https://")):
        data, problem = agent._fetch_image_bytes(source)
    else:
        data, problem = agent._read_local_image(source)
    if problem is not None:
        return f"ERROR: {problem} {_agent.SHOW_IMAGE_NO_CURL}"
    try:
        fetched = source.lower().startswith(("http://", "https://"))
        path = agent._store_picture(
            data, caption or source.rsplit("/", 1)[-1], "show_image",
            agent._brings_outside_content("show_image", {"source": source}),
            source if fetched else "",
        )
    except ValueError:
        return "ERROR: those bytes are not a displayable image (png/jpg/gif/webp only)."
    except OSError as exc:
        return f"ERROR: could not store the image ({exc})."
    ocr_from = path if fetched else (_agent.files.resolved(source, agent.cwd) or path)
    words = (
        _agent.SHOW_IMAGE_WORDS.format(path=ocr_from)
        if _agent.ocr.unavailable_reason() is None
        else ""
    )
    alt = re.sub(r"\s+", " ", caption).replace("[", "").replace("]", "").strip()
    if video := _agent.web.thumbnail_video_id(source):
        return _agent.tools.ToolOutcome(
            (
                "Video still ready — it is attached to this turn, so look at it and "
                "make sure it really is the video the user meant. "
                if agent._takes_pictures()
                else _agent.SHOW_IMAGE_UNSEEN.format(what="Video still", words=words)
            )
            + "The line below is "
            "the picture AND the player in ONE card: include it in your answer "
            "EXACTLY as written (do not alter the path or the link), and do NOT "
            "write a separate link to the same video anywhere in the answer:\n\n"
            + agent._remember_shown(
                f"[![{alt or 'video'}]({path})](https://www.youtube.com/watch?v={video})"
            ),
            images=(str(path),),
        )
    return _agent.tools.ToolOutcome(
        (
            "Image ready — it is attached to this turn, so look at it and make "
            "sure it really shows what the user asked for. "
            if agent._takes_pictures()
            else _agent.SHOW_IMAGE_UNSEEN.format(what="Image", words=words)
        )
        + "Include this line in "
        "your answer EXACTLY as written (do not alter the path):\n\n"
        + agent._remember_shown(f"![{alt or 'image'}]({path})"),
        images=(str(path),),
    )


def store_picture(
    agent: Any, data: bytes, hint: str, tool: str, outside: bool, source: str = ""
) -> Path:
    """Store a picture in the media store and record provenance beside it."""
    from . import agent as _agent

    already = _agent.media.stored(data, agent.media_dir)
    path = _agent.media.store(data, agent.media_dir, hint)
    if already is not None and _agent.provenance.artefact_source(path) is None:
        _agent.provenance.record_artefact(path, _agent.UNRECORDED_PICTURE)
        return path
    _agent.provenance.record_artefact(
        path,
        _agent.provenance.ArtefactSource(
            tool=tool,
            outside=outside,
            source=source,
            what=(
                "a picture from outside this machine" if outside
                else "a picture made on this machine"
            ),
        ),
    )
    return path


def remember_shown(agent: Any, line: str) -> str:
    """Keep a display line show_image handed over (#430)."""
    agent._shown_images.append(line)
    return line


def search_media(agent: Any, recording: Any, query: str, language: str = "") -> str:
    """Where something is SAID, as times to go and look at."""
    from . import agent as _agent

    try:
        transcript_obj = agent._transcript(recording, language)
    except _agent.recordings.RecordingError as exc:
        return f"ERROR: {exc}"
    hits = _agent.recordings.search_transcript(transcript_obj, query)
    head = [
        _agent.recordings.classification(transcript_obj),
        f"Full transcript: {transcript_obj.path}",
    ]
    if not hits:
        return "\n\n".join(
            head
            + [
                f"No line contains {query!r}. That means it is not in these "
                "CAPTIONS — it does not mean it was never said or never shown. "
                "Something shown without being mentioned is only findable by "
                "looking: step through with at= and every=."
            ]
        )
    lines = [
        f'- at="{_agent.recordings.format_time(cue.start)}" — {cue.text}' for cue in hits
    ]
    return "\n\n".join(
        head
        + [
            f"{len(hits)} moment(s) mention {query!r}. Look at one with "
            f"read_media(source=…, at=…):",
            "\n".join(lines),
        ]
    )


def read_words(agent: Any, recording: Any, at: str, duration: str, language: str = "") -> str:
    """The words spoken over a stretch, with what they ARE stated first."""
    from . import agent as _agent

    try:
        transcript_obj = agent._transcript(recording, language)
        start = _agent.recordings.parse_time(at) if at else 0.0
        span = _agent.recordings.parse_time(duration)
    except _agent.recordings.RecordingError as exc:
        return f"ERROR: {exc}"
    cues = _agent.recordings.window(transcript_obj, start, start + span)
    head = [
        _agent.recordings.classification(transcript_obj),
        f"Full transcript: {transcript_obj.path}",
    ]
    if not cues:
        return "\n\n".join(
            head
            + [
                f"No caption lines between {_agent.recordings.format_time(start)} and "
                f"{_agent.recordings.format_time(start + span)}. There are no CUES "
                "there — that is not the same as nobody speaking. Look at the "
                "picture if you need to know what is happening."
            ]
        )
    body = "\n".join(
        f"[{_agent.recordings.format_time(cue.start)}] {cue.text}" for cue in cues
    )
    (head_cap, _tail), _source = agent._output_caps()
    if len(body) > head_cap:
        body = body[:head_cap] + (
            f"\n\n[aish: cut here. Ask for a shorter duration=, or read "
            f"{transcript_obj.path} directly.]"
        )
    return "\n\n".join(head + [body])


def transcript(agent: Any, recording: Any, language: str = "") -> recordings.Transcript:
    """This recording's captions, converted once per session."""
    from . import agent as _agent

    prefer = language or agent.caption_language
    key = f"{recording.identity}:{prefer}"
    cached = agent._transcripts.get(key)
    if cached is None:
        cached = _agent.recordings.load_transcript(
            recording, agent.transcripts_dir, prefer=prefer
        )
        agent._transcripts[key] = cached
    return cached


def read_media(
    agent: Any,
    source: str,
    at: str,
    count: Any,
    every: str,
    chapter: Any,
    query: str = "",
    duration: str = "",
    language: str = "",
) -> str:
    """Look at a recording: the structural map, then frames from it."""
    from . import agent as _agent

    try:
        rec = agent._recording(source)
    except _agent.recordings.RecordingError as exc:
        return f"ERROR: {exc}"

    if query and (at or chapter or duration or every or count):
        return (
            "ERROR: search= finds WHERE something is said; at=, chapter=, "
            "duration=, count= and every= read a place you already know. "
            "Search first, then look at what it returns."
        )
    if query:
        return agent._search_media(rec, query, language)
    if duration:
        return agent._read_words(rec, at, duration, language)

    header = [_agent.recordings.summary(rec)]
    if description := _agent.recordings.describe(rec):
        header.append(description)

    try:
        wanted = agent._frame_times(rec, at, count, every, chapter)
    except _agent.recordings.RecordingError as exc:
        return "\n\n".join(header + [f"ERROR: {exc}"])
    if not wanted:
        return "\n\n".join(header)

    lines: list[str] = []
    stored: list[str] = []
    for seconds in wanted:
        try:
            data, actual = _agent.recordings.frame(rec, seconds)
        except _agent.recordings.RecordingError as exc:
            lines.append(f"*(no frame at {_agent.recordings.format_time(seconds)}: {exc})*")
            continue
        stamp = _agent.recordings.format_time(actual)
        try:
            path = agent._store_picture(
                data, f"{rec.identity} at {stamp}", "read_media",
                agent._brings_outside_content("read_media", {"source": source}),
            )
        except (ValueError, OSError) as exc:
            lines.append(f"*(the frame at {stamp} could not be stored: {exc})*")
            continue
        stored.append(str(path))
        said = agent._words_at(rec, actual)
        lines.append(
            f"Frame at {stamp}.{said} Include this line in your answer if the "
            f"user should see it:\n\n![{rec.title or 'frame'} at {stamp}]({path})"
        )
    if not stored:
        return "\n\n".join(header + lines)
    frames_line = _agent.FRAMES_ATTACHED if agent._takes_pictures() else _agent.FRAMES_UNSEEN
    text = "\n\n".join(header + [frames_line.format(count=len(stored))] + lines)
    return _agent.tools.ToolOutcome(text, images=tuple(stored))


def words_at(agent: Any, recording: Any, seconds: float) -> str:
    """The caption line beside a frame, or nothing at all."""
    from . import agent as _agent

    if not recording.caption_tracks:
        return ""
    try:
        said = _agent.recordings.spoken_at(agent._transcript(recording), seconds)
    except (_agent.recordings.RecordingError, OSError, _agent.web.BlockedURLError):
        return ""
    return f' Said here: "{said}".' if said else ""


def recording(agent: Any, source: str) -> recordings.Recording:
    """Probe once per session, then seek."""
    from . import agent as _agent

    key = _agent.web.strip_tracking(source.strip())
    cached, probed_at = agent._recordings.get(key, (None, 0.0))
    if cached is not None and agent._still_resolvable(cached, probed_at):
        return cached
    rec = _agent.recordings.probe(key)
    agent._recordings[key] = (rec, _agent.time.time())
    return rec


def still_resolvable(recording: recordings.Recording, probed_at: float) -> bool:
    """A local file never goes stale; a signed stream URL does."""
    from . import agent as _agent

    if recording.is_local:
        return True
    now = _agent.time.time()
    if recording.expires_at:
        return now < recording.expires_at - 60
    return now - probed_at < _agent.recordings.URL_TTL_SECONDS


def frame_times(
    agent: Any, recording: recordings.Recording, at: str, count: Any, every: str, chapter: Any
) -> list[float]:
    """Which moments this call is asking for."""
    from . import agent as _agent

    if at and chapter:
        raise _agent.recordings.RecordingError(
            "give either at= or chapter=, not both — they name different places."
        )
    if not recording.has_video or recording.is_live:
        return []

    step = _agent.recordings.parse_time(every) if every else 0.0
    how_many = max(1, int(count or 1))
    if how_many > 1 and not step:
        raise _agent.recordings.RecordingError(
            "count= needs every= as well, or every frame would come from the "
            "same moment. Example: count=4, every=\"30s\"."
        )
    if step and not count:
        raise _agent.recordings.RecordingError(
            "every= needs count= as well, or there is no second frame for the "
            "step to reach. Example: count=4, every=\"30s\"."
        )

    if chapter:
        index = int(chapter)
        if not recording.chapters:
            raise _agent.recordings.RecordingError(
                "this recording publishes no chapters; use at= with a time instead."
            )
        if not 1 <= index <= len(recording.chapters):
            raise _agent.recordings.RecordingError(
                f"there is no chapter {index} — the map lists "
                f"{len(recording.chapters)}."
            )
        start = recording.chapters[index - 1].start
        end = (
            recording.chapters[index].start
            if index < len(recording.chapters)
            else recording.duration or start + 60
        )
        if not step:
            how_many = min(_agent.MEDIA_FRAMES_PER_CALL, 3)
            step = max(1.0, (end - start) / (how_many + 1))
        base = start + step / 2
    elif at:
        base = _agent.recordings.parse_time(at)
    else:
        if step or how_many > 1:
            raise _agent.recordings.RecordingError(
                "count= and every= step from somewhere — give at= or chapter= "
                "as well. Example: at=\"1:00\", count=4, every=\"30s\"."
            )
        base = min(30.0, recording.duration * 0.05) if recording.duration else 1.0
        how_many, step = 1, 0.0

    times = [base + i * step for i in range(how_many)]
    if recording.duration:
        times = [t for t in times if t < recording.duration]
        if not times:
            raise _agent.recordings.RecordingError(
                f"{_agent.recordings.format_time(base)} is past the end — this "
                f"recording is {_agent.recordings.format_time(recording.duration)} long."
            )
    return times[:_agent.MEDIA_FRAMES_PER_CALL]


def read_pdf(
    agent: Any,
    source: str,
    pages_spec: str,
    query: str,
    section: str = "",
    resolved: Path | None = None,
) -> str:
    """Read a PDF as text, with what the document IS stated before any of it."""
    from . import agent as _agent

    source = source.strip()
    if not source:
        return "ERROR: read_pdf needs a source (a path to a PDF, or its URL)."
    path, problem = (resolved, None) if resolved is not None else agent._resolve_pdf(source)
    if problem is not None:
        return f"ERROR: {problem}"
    if agent._is_evidence_frame(str(path)):
        return _agent.EVIDENCE_FRAME_NOT_A_FILE.format(path=path)
    if agent._is_tool_output_cache(str(path)):
        return _agent.TOOL_OUTPUT_NOT_A_FILE.format(path=path)
    if (picture := agent._picture_at(str(path))) is not None:
        return agent._read_picture(picture)
    try:
        rendition = _agent.documents.convert(
            path, agent.documents_dir, agent._pdf_origin(source, path)
        )
    except _agent.documents.DocumentError as exc:
        return f"ERROR: {exc}"
    except Exception as exc:  # a corrupt PDF must not end the task
        return f"ERROR: {Path(path).name} could not be converted ({type(exc).__name__}: {exc})."

    numbers: list[int] = []
    entries: list[tuple[int, int, str]] = []
    found: tuple[str, list[int]] | None = None
    if section and not query:
        entries = _agent.documents.outline(path)
        if entries:
            found = _agent.documents.outline_section(entries, section, rendition.total_pages)
        if found is not None:
            numbers = found[1]
    if pages_spec and not section and not query:
        try:
            numbers = _agent.documents.parse_pages(pages_spec, rendition.total_pages)
        except _agent.documents.DocumentError as exc:
            return f"ERROR: {exc}"
    try:
        rendition = _agent.documents.recognise_scans(
            rendition, path, numbers, should_stop=agent._cancel.is_set
        )
    except Exception as exc:  # reading a scan's words must never end the task
        rendition = dataclasses.replace(
            rendition,
            unread_reason=f"text recognition failed ({type(exc).__name__}: {exc})",
        )

    header = [
        _agent.documents.summary(rendition, pictures=agent._takes_pictures()),
        f"Full text: {rendition.path}\n"
        "(read_file it for any page, or grep it — it needs no approval, and "
        "re-calling read_pdf for another page or search is free.)",
    ]
    if query:
        return "\n\n".join(header + [agent._pdf_search(rendition, query)])
    if section:
        if not entries:
            return "\n\n".join(header + [
                f"no section called {section!r} — this document declares "
                "no outline. Use search= to find it, or pages=."
            ])
        if found is None:
            return "\n\n".join(header + [
                f"no section called {section!r} — the document's outline:\n"
                + "\n".join(_agent.documents.outline_lines(entries))
            ])
        title, numbers = found
        header.append(
            f"[section: {title} — page(s) {_agent.documents.page_ranges(numbers)}]"
        )
    if numbers:
        body = _agent.documents.pages_text(rendition, numbers)
        lines, page_images = agent._pdf_page_images(path, rendition, numbers)
        text = "\n\n".join(header + [body] + lines)
        return _agent.tools.ToolOutcome(text, images=tuple(page_images)) if page_images else text
    opening = [agent._pdf_opening(rendition)]
    entries = _agent.documents.outline(path)
    if entries:
        opening.insert(0, "Outline (read one part with section=…):\n" + "\n".join(
            _agent.documents.outline_lines(entries)
        ))
    return "\n\n".join(header + opening)


def read_file_or_picture(agent: Any, path: str, offset: int, limit: int, section: str) -> str:
    """read_file's body: dispatches PDF bytes and OCR-readable images safely."""
    from . import agent as _agent

    target = _agent.files.resolve(path, agent.cwd)
    head = agent._head_of(target)
    lines_asked = [
        name for name, given in
        (("offset", offset > 1), ("limit", limit != _agent.files.READ_MAX_LINES))
        if given
    ]
    if head.startswith(b"%PDF"):
        served = agent._read_pdf(str(target), "", "", section, resolved=target)
        if lines_asked:
            served += (
                f"\n\n({' and '.join(lines_asked)} do(es) not apply to a PDF: read "
                "it by page with read_pdf(pages=…), or read_file the rendition named "
                "above.)"
            )
        return served
    if _agent.ocr.picture_format(head) is not None:
        return agent._read_picture(
            target, ignored=lines_asked + (["section"] if section else [])
        )
    return _agent.files.read_file(path, agent.cwd, offset=offset, limit=limit, section=section)


def head_of(target: Path) -> bytes:
    """The first 16 bytes of a file, or b"" when it cannot be opened."""
    try:
        with target.open("rb") as handle:
            return handle.read(16)
    except OSError:
        return b""


def picture_at(agent: Any, path: str) -> Path | None:
    """Target Path if its magic bytes are a picture OCR reads, else None."""
    from . import agent as _agent

    target = _agent.files.resolve(path, agent.cwd)
    return target if _agent.ocr.picture_format(agent._head_of(target)) is not None else None


def read_picture(agent: Any, path: Path, ignored: list[str] | None = None) -> str:
    """A picture file's words, read by aish's OCR: the map first, then text."""
    from . import agent as _agent

    try:
        rendition = _agent.documents.convert_picture(
            path, agent.documents_dir, agent._picture_origin(path)
        )
    except _agent.documents.DocumentError as exc:
        return (
            f"ERROR: {_agent.provenance.disarm_markers(str(exc))}."
            + _agent.documents.NO_SHELL_OCR.format(what="picture")
        )
    try:
        rendition = _agent.documents.recognise_scans(
            rendition, path, [1], should_stop=agent._cancel.is_set
        )
    except Exception as exc:  # reading a picture's words must never end the task
        rendition = dataclasses.replace(
            rendition,
            unread_reason=f"text recognition failed ({type(exc).__name__}: {exc})",
        )
    head = agent._head_of(path)
    try:
        small_enough = path.stat().st_size <= _agent.media.IMAGE_MAX_BYTES
    except OSError:
        small_enough = False
    parts = [
        _agent.documents.picture_summary(
            rendition,
            pictures=agent._takes_pictures(),
            showable=_agent.media.sniff(head) is not None and small_enough,
        ),
        f"Text: {rendition.path}\n(re-reading this picture is free: its words are "
        "cached by its content.)",
    ]
    if ignored:
        parts.append(
            f"({', '.join(ignored)} do(es) not apply to a picture: this is all of it.)"
        )
    parts.append(_agent.documents.pages_text(rendition, [1]))
    return "\n\n".join(parts)


def picture_origin(agent: Any, path: Path) -> provenance.ArtefactSource:
    """Record whether a picture's OCR rendition came from outside content (#319)."""
    from . import agent as _agent

    outside = agent._reads_outside_content(str(path))
    return _agent.provenance.ArtefactSource(
        tool="read_file",
        outside=outside,
        what=(
            "aish's OCR of a picture that came from outside this machine"
            if outside
            else "aish's OCR of a picture on this machine"
        ),
    )


def resolve_pdf(agent: Any, source: str) -> tuple[Path, str | None]:
    """A local PDF path for `source`, fetching it first when it is a URL."""
    from . import agent as _agent

    if source.lower().startswith(("http://", "https://")):
        try:
            data, content_type = _agent.web.fetch_binary(source, _agent.PDF_MAX_BYTES)
        except _agent.web.BlockedURLError as exc:
            return Path(), f"blocked: {exc}. Use a normal public URL."
        except Exception as exc:
            return Path(), f"could not fetch that URL ({type(exc).__name__}: {exc})."
        if len(data) > _agent.PDF_MAX_BYTES:
            return Path(), (
                f"that PDF is larger than {_agent.PDF_MAX_BYTES // (1024 * 1024)} MB."
            )
        if not data.startswith(b"%PDF"):
            return Path(), (
                f"that URL returned {content_type}, not a PDF — it is probably the "
                "page the PDF is linked from. Use read_url on it to find the real "
                "file, or say you could not reach the document."
            )
        try:
            agent.documents_dir.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256(data).hexdigest()[:16]
            stem = _agent.documents.slug(source.rsplit("/", 1)[-1]) or "download"
            target = agent.documents_dir / f"{digest}-{stem}.pdf"
            if not target.exists():
                target.write_bytes(data)
        except OSError as exc:
            return Path(), f"could not save the downloaded PDF ({exc})."
        _agent.provenance.record_artefact(
            target,
            _agent.provenance.ArtefactSource(
                tool="read_pdf",
                outside=True,
                source=source,
                what="a PDF aish fetched from the web",
            ),
        )
        return target, None

    path = _agent.files.resolved(source, agent.cwd)
    if path is None:
        return Path(), f"could not resolve {source!r}."
    if not _agent.files.within_roots(agent.workspace_roots(), path):
        return Path(), (
            f"{path} is outside this session's directories. Ask the user to "
            "/add-dir its folder."
        )
    if not path.is_file():
        return Path(), f"no such file: {path}"
    return path, None


def pdf_origin(agent: Any, source: str, path: Path) -> provenance.ArtefactSource:
    """Record whether a PDF rendition came from outside content (#319)."""
    from . import agent as _agent

    fetched = agent._brings_outside_content("read_pdf", {"source": source})
    outside = fetched or agent._reads_outside_content(str(path))
    return _agent.provenance.ArtefactSource(
        tool="read_pdf",
        outside=outside,
        source=source if fetched else "",
        what=(
            "aish's text rendition of a PDF that came from outside this machine"
            if outside
            else "aish's text rendition of a PDF on this machine"
        ),
    )


def pdf_search(rendition: documents.Rendition, query: str) -> str:
    """Matching lines by page, flagging OCR hits and unread scan pages."""
    from . import agent as _agent

    hits = _agent.documents.search(rendition, query)
    recognised = {p.number for p in rendition.pages if p.ocr == "text"}
    unread = rendition.unread_scans
    note = (
        f" Scan page(s) {_agent.documents.page_ranges(list(unread))} were NOT searched — "
        "their words are not in the text (see the map above)."
        if unread
        else ""
    )
    if not hits:
        return f"No line contains {query!r}.{note}"
    lines = [f"Lines containing {query!r}:"]
    lines.extend(
        f"  p{page}{' (OCR page)' if page in recognised else ''}: {text}" for page, text in hits
    )
    if note:
        lines.append(note.strip())
    return "\n".join(lines)


def pdf_opening(agent: Any, rendition: documents.Rendition) -> str:
    """As much of the document as fits the backend's real output budget."""
    from . import agent as _agent

    (head, _tail), _source = agent._output_caps()
    text = rendition.text().strip()
    if len(text) <= head:
        return text
    chunks: list[str] = []
    used = 0
    for number in range(1, rendition.total_pages + 1):
        chunk = _agent.documents.pages_text(rendition, [number])
        if used + len(chunk) > head and chunks:
            break
        chunks.append(chunk)
        used += len(chunk)
    shown = len(chunks)
    return "\n\n".join(chunks) + (
        f"\n\n[aish: pages 1-{shown} of {rendition.total_pages} shown. Read on with "
        f'read_pdf(source=…, pages="{shown + 1}-{rendition.total_pages}"), or jump '
        "straight to what you need with search=.]"
    )


def pdf_page_images(
    agent: Any, path: Path, rendition: documents.Rendition, numbers: list[int]
) -> tuple[list[str], list[str]]:
    """(markdown lines, stored paths) for requested scan pages."""
    from . import agent as _agent

    if not agent._takes_pictures():
        return [], []
    facts = {page.number: page for page in rendition.pages}
    wanted = [n for n in numbers if n in facts and facts[n].is_scan]
    if not wanted:
        return [], []
    out: list[str] = []
    stored_paths: list[str] = []
    for number in wanted[: _agent.PDF_MAX_PAGE_IMAGES]:
        try:
            data = _agent.documents.page_png(path, number)
            stored = agent._store_picture(
                data, f"{rendition.source} p{number}", "read_pdf",
                agent._reads_outside_content(str(path)),
            )
        except (_agent.documents.DocumentError, ValueError, OSError) as exc:
            out.append(f"*(page {number} could not be rendered as an image: {exc})*")
            continue
        stored_paths.append(str(stored))
        out.append(
            f"Page {number} has no text layer. It is rendered as a picture attached "
            "to this turn — read it from there, and include this line in your answer "
            f"if the user should see it too:\n\n![{rendition.source} page {number}]({stored})"
        )
    if len(wanted) > _agent.PDF_MAX_PAGE_IMAGES:
        rest = ", ".join(str(n) for n in wanted[_agent.PDF_MAX_PAGE_IMAGES :])
        out.append(
            f"*(pages {rest} are also scans; ask for them in a smaller pages= "
            f"range — at most {_agent.PDF_MAX_PAGE_IMAGES} page images come back at once.)*"
        )
    return out, stored_paths


def fetch_image_bytes(url: str) -> tuple[bytes, str | None]:
    """(bytes, None) or (b"", problem), server-side so the browser never fetches."""
    from . import agent as _agent

    try:
        data, content_type = _agent.web.fetch_binary(url, _agent.media.IMAGE_MAX_BYTES)
    except _agent.web.BlockedURLError as exc:
        return b"", f"blocked: {exc}. Use a normal public image URL."
    except urllib.error.HTTPError as exc:
        return b"", (
            f"the server answered HTTP {exc.code} for that URL. Do NOT guess "
            "another image URL — a filename built from the headline will 404 "
            "the same way. read_url the page and use a URL from its "
            "'images on this page' list VERBATIM; if there is none, say you "
            "could not find a usable picture."
        )
    except Exception as exc:  # transport, DNS, timeout, TLS — all recoverable
        return b"", f"could not fetch that URL ({type(exc).__name__}: {exc})."
    if len(data) > _agent.media.IMAGE_MAX_BYTES:
        return b"", (
            f"that image is larger than {_agent.media.IMAGE_MAX_BYTES // (1024 * 1024)} MB. "
            "Look for a smaller version."
        )
    if _agent.media.sniff(data) is None:
        return b"", (
            f"that URL is not an image — the server returned {content_type}, not "
            "picture data. It is probably the page the image sits on, or a "
            "hotlink block. Get the direct image file URL and try again."
        )
    return data, None


def read_local_image(agent: Any, source: str) -> tuple[bytes, str | None]:
    """Read a local image confined to workspace roots and never an evidence frame."""
    from . import agent as _agent

    path = _agent.files.resolved(source, agent.cwd)
    if path is None:
        return b"", f"could not resolve {source!r}."
    if agent._is_evidence_frame(str(path)):
        return b"", (
            f"{path} is a picture aish stored of a page it drove, kept as a "
            "record for the user. It is not readable as image content and "
            "there is no folder to add: the user already sees it on the "
            "step it belongs to. To find out what that page says, read it."
        )
    if not _agent.files.within_roots(agent.workspace_roots(), path):
        return b"", (
            f"{path} is outside this session's directories, so it could not be "
            "displayed even if stored. Ask the user to /add-dir its folder."
        )
    if not path.is_file():
        return b"", f"no such file: {path}"
    try:
        data = path.read_bytes()[: _agent.media.IMAGE_MAX_BYTES + 1]
    except OSError as exc:
        return b"", f"could not read {path} ({exc})."
    if len(data) > _agent.media.IMAGE_MAX_BYTES:
        return b"", f"{path} is larger than {_agent.media.IMAGE_MAX_BYTES // (1024 * 1024)} MB."
    if _agent.media.sniff(data) is None:
        return b"", f"{path} is not a png/jpg/gif/webp image."
    return data, None
