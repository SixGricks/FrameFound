"""The Speaker: the API (ADR-0029).

Choose the model and the voice that read scripts aloud, read one, and
listen to what was made. Reading is for anyone signed in; every change is
an administrator's, as on the rest of the AI models page, and is refused
(409) where models cannot run.

A script is read by a job on the local AI lane, so it waits its turn and is
held to the memory budgets like any other model. The file goes to
`Narration` under the library's output folder; it is marked as a synthetic
voice in its own metadata and has a row in `spoken_audio`, and neither can
be turned off (ai/speaker.py). Nothing here calls a paid service.

A non-administrator is never sent a server path.
"""

import asyncio
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from framefound.ai import speaker, synthetic_wav
from framefound.api.v1.local_models import (
    NO_SUCH_JOB,
    QUEUE_DOWN,
    Changing,
    DepsDep,
    JobOut,
    _emails,
    _job_out,
    _wake,
)
from framefound.auth import service as auth_service
from framefound.auth.deps import CurrentUser, DbDep, client_ip, require_admin
from framefound.db.models import Library, LocalAiJob, LocalModel, SpokenAudio
from framefound.local_models import jobs, registry
from framefound.local_models.deps import Deps
from framefound.local_models.kinds import voice_label
from framefound.local_models.settings_store import load_config, save_config

router = APIRouter(prefix="/local-models/speaker", tags=["local-models"])

KIND = "speak"
SHOWN = 20
SCRIPT_SHOWN = 400
NO_SUCH_LIBRARY = "That library is not in the catalogue."
NO_SUCH_FILE = "That file is not on the list of what the Speaker has made."
FILE_GONE = "The file is no longer where the Speaker wrote it."


class _Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class SpeakerModel(_Out):
    id: uuid.UUID
    name: str
    licence: str = ""


class VoiceOut(_Out):
    id: str
    label: str


class SpokenOut(_Out):
    """One file the Speaker made. `synthetic` is always true: it is here so
    that everything that lists these files says so in the same word."""

    id: uuid.UUID
    purpose: str
    title: str
    library: str | None = None
    # The file on the server; an administrator's.
    path: str | None = None
    fallback: bool = False
    voice: str
    voice_label: str
    voice_licence: str = ""
    model: str
    engine: str
    script: str
    speed: float
    audio_seconds: float
    seconds: float | None = None
    created_at: datetime
    synthetic: bool = True


class SpeakerOut(_Out):
    models: list[SpeakerModel] = []
    model_id: str = ""
    voice: str = ""
    speed: float = 1.0
    voices: list[VoiceOut] = []
    # Why nothing can be read now; None when a script can be.
    problem: str | None = None
    sample_script: str = speaker.SAMPLE_SCRIPT
    max_script: int = speaker.MAX_SCRIPT
    spoken: list[SpokenOut] = []
    jobs: list[JobOut] = []


class SpeakerSettings(BaseModel):
    # Each is left as it is when not sent. "" for model_id chooses none.
    model_id: str | None = None
    voice: str | None = Field(default=None, max_length=100)
    speed: float | None = None


class SpeakIn(BaseModel):
    script: str = Field(max_length=speaker.MAX_SCRIPT * 2)
    library_id: uuid.UUID
    title: str = Field(default="", max_length=200)
    # None: the voice and speed chosen under Speaker.
    voice: str | None = Field(default=None, max_length=100)
    speed: float | None = None


def _spoken_out(row: SpokenAudio, libraries: dict[uuid.UUID, str], *, admin: bool) -> SpokenOut:
    return SpokenOut(
        id=row.id,
        purpose=row.purpose,
        title=row.title,
        library=libraries.get(row.library_id) if row.library_id else None,
        path=row.path if admin else None,
        fallback=row.fallback,
        voice=row.voice,
        voice_label=voice_label(row.voice) or row.voice,
        voice_licence=row.voice_licence,
        model=f"{row.model}@{row.model_revision[:7]}",
        engine=row.engine,
        script=row.script[:SCRIPT_SHOWN],
        speed=row.speed,
        audio_seconds=row.audio_seconds,
        seconds=row.seconds,
        created_at=row.created_at,
    )


async def _state(db: AsyncSession, deps: Deps, *, admin: bool) -> SpeakerOut:
    config = await load_config(db)
    speaking = {name for name, kind in deps.kinds.items() if kind.speaks}
    models = (
        (
            await db.scalars(
                select(LocalModel)
                .where(LocalModel.runtime.in_(speaking), LocalModel.state == registry.INSTALLED)
                .order_by(LocalModel.repo_id, LocalModel.revision)
            )
        ).all()
        if speaking
        else []
    )
    out = SpeakerOut(
        models=[
            SpeakerModel(
                id=model.id,
                name=f"{model.repo_id}@{model.revision[:7]}"
                + (f" ({model.variant})" if model.variant not in ("", "model") else ""),
                licence=model.licence_name or model.licence,
            )
            for model in models
        ],
        model_id=config.speaker_model_id,
        voice=config.speaker_voice,
        speed=config.speaker_speed,
    )
    found, problem = await speaker.ready(
        db,
        config,
        deps.settings,
        known=deps.kinds,
        system=deps.system or None,
        machine=deps.machine or None,
    )
    out.problem = problem
    if found is not None:
        out.voices = [VoiceOut(id=one.id, label=one.label) for one in found.voices]
        if found.voice(out.voice) is None:
            first = found.voice(speaker.DEFAULT_VOICE) or found.voices[0]
            out.voice = first.id
    rows = (
        await db.scalars(select(SpokenAudio).order_by(SpokenAudio.created_at.desc()).limit(SHOWN))
    ).all()
    names = {library.id: library.name for library in (await db.scalars(select(Library))).all()}
    out.spoken = [_spoken_out(row, names, admin=admin) for row in rows]
    active = (
        await db.scalars(
            select(LocalAiJob)
            .where(LocalAiJob.kind == KIND, LocalAiJob.state.in_(jobs.ACTIVE))
            .order_by(LocalAiJob.created_at)
        )
    ).all()
    newest_failed = await db.scalar(
        select(LocalAiJob)
        .where(LocalAiJob.kind == KIND, LocalAiJob.state.not_in(jobs.ACTIVE))
        .order_by(LocalAiJob.created_at.desc())
        .limit(1)
    )
    shown = [*active]
    if newest_failed is not None and newest_failed.state != "done":
        shown.append(newest_failed)
    emails = await _emails(db, {job.requested_by for job in shown if job.requested_by})
    out.jobs = [_job_out(job, admin=admin, now=deps.now(), emails=emails) for job in shown]
    return out


@router.get("", response_model=SpeakerOut)
async def speaker_state(user: CurrentUser, db: DbDep, deps: DepsDep) -> SpeakerOut:
    """The Speaker: the models that can read aloud, the one chosen and its
    voices, why nothing can be read (if so), the newest files it made and
    any script being read now. Changes nothing."""
    return await _state(db, deps, admin=user.role == "admin")


@router.put("/settings", response_model=SpeakerOut, dependencies=[require_admin])
async def save_speaker(
    request: Request, user: CurrentUser, db: DbDep, deps: Changing, body: SpeakerSettings
) -> SpeakerOut:
    """Choose the Speaker's model, voice and speed. A model must be installed
    and be one that reads aloud; a voice must be one that model has."""
    config = await load_config(db)
    if body.model_id is not None:
        config.speaker_model_id = body.model_id.strip()
    if body.speed is not None:
        try:
            config.speaker_speed = speaker.clean_speed(body.speed)
        except speaker.SpeakerFailed as err:
            raise HTTPException(400, str(err)) from None
    if config.speaker_model_id:
        found, problem = await speaker.ready(
            db,
            config,
            deps.settings,
            known=deps.kinds,
            system=deps.system or None,
            machine=deps.machine or None,
        )
        if found is None:
            raise HTTPException(409, problem or speaker.MODEL_GONE)
        wanted = config.speaker_voice if body.voice is None else body.voice.strip()
        if body.voice is not None and found.voice(wanted) is None:
            raise HTTPException(400, speaker.NO_SUCH_VOICE)
        if found.voice(wanted) is None:
            # The model changed and the old voice is not one of its own.
            wanted = (found.voice(speaker.DEFAULT_VOICE) or found.voices[0]).id
        config.speaker_voice = wanted
    elif body.voice is not None:
        config.speaker_voice = body.voice.strip()
    await save_config(db, config)
    await auth_service.audit(
        db,
        "local_models.speaker_changed",
        actor_user_id=user.id,
        ip=client_ip(request),
        detail={
            "model_id": config.speaker_model_id,
            "voice": config.speaker_voice,
            "speed": config.speaker_speed,
        },
    )
    await db.commit()
    return await _state(db, deps, admin=True)


@router.post("/speak", response_model=JobOut, status_code=202, dependencies=[require_admin])
async def speak(
    request: Request, user: CurrentUser, db: DbDep, deps: Changing, body: SpeakIn
) -> JobOut:
    """Read a script aloud. The WAV is written to `Narration` under the
    library's output folder, marked as a synthetic voice in the file and in
    the catalogue. It is a job: it waits its turn behind other local AI
    work and for the memory budget."""
    try:
        script = speaker.clean_script(body.script)
        if body.speed is not None:
            speaker.clean_speed(body.speed)
    except speaker.SpeakerFailed as err:
        raise HTTPException(400, str(err)) from None
    if await db.get(Library, body.library_id) is None:
        raise HTTPException(404, NO_SUCH_LIBRARY)
    config = await load_config(db)
    found, problem = await speaker.ready(
        db,
        config,
        deps.settings,
        known=deps.kinds,
        system=deps.system or None,
        machine=deps.machine or None,
    )
    if found is None:
        raise HTTPException(409, problem or speaker.MODEL_GONE)
    if body.voice is not None and found.voice(body.voice) is None:
        raise HTTPException(400, speaker.NO_SUCH_VOICE)
    payload: dict[str, Any] = {
        "script": script,
        "library_id": str(body.library_id),
        "title": body.title.strip(),
    }
    if body.voice is not None:
        payload["voice"] = body.voice
    if body.speed is not None:
        payload["speed"] = body.speed
    job = await jobs.create(
        db,
        KIND,
        subject=body.title.strip() or "Narration",
        model_id=found.id,
        priority=jobs.PRIORITY_ASKED,
        user_id=user.id,
        payload=payload,
        unique=False,
    )
    job_id = job.id
    await db.commit()
    if not await _wake(deps.settings):
        await db.execute(delete(LocalAiJob).where(LocalAiJob.id == job_id))
        await db.commit()
        raise HTTPException(503, QUEUE_DOWN)
    await auth_service.audit(
        db,
        "local_models.spoke",
        actor_user_id=user.id,
        ip=client_ip(request),
        detail={"characters": len(script), "library_id": str(body.library_id)},
    )
    await db.commit()
    shown = await db.get(LocalAiJob, job_id, populate_existing=True)
    if shown is None:
        raise HTTPException(404, NO_SUCH_JOB)
    emails = await _emails(db, {user.id})
    return _job_out(shown, admin=True, now=deps.now(), emails=emails)


@router.get("/spoken/{spoken_id}/audio")
async def spoken_audio(spoken_id: uuid.UUID, user: CurrentUser, db: DbDep) -> FileResponse:
    """The sound of one file the Speaker made, to listen to on the page.
    Only a file that is on the list and still carries its mark is sent."""
    row = await db.get(SpokenAudio, spoken_id)
    if row is None:
        raise HTTPException(404, NO_SUCH_FILE)
    path = Path(row.path)

    def marked() -> bool:
        try:
            mark = synthetic_wav.read_mark(path.read_bytes())
        except OSError:
            return False
        return mark is not None and mark.synthetic

    if not await asyncio.to_thread(marked):
        raise HTTPException(404, FILE_GONE)
    return FileResponse(path, media_type="audio/wav", filename=path.name)
