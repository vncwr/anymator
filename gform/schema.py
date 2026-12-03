"""Data models and constants for Google Forms FB_PUBLIC_LOAD_DATA_ schemas."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import IntEnum
from typing import Any


class RawItemType(IntEnum):
    """Google Forms internal FB_PUBLIC_LOAD_DATA_ item[3] type codes."""

    SHORT_ANSWER = 0
    PARAGRAPH = 1
    MULTIPLE_CHOICE = 2
    DROPDOWN = 3
    CHECKBOXES = 4
    LINEAR_SCALE = 5
    TITLE_DESCRIPTION = 6
    GRID = 7
    SECTION_HEADER = 8
    DATE = 9
    TIME = 10
    IMAGE = 11
    VIDEO = 12
    FILE_UPLOAD = 13
    RATING = 18


class EmailMode(IntEnum):
    """Google Forms v[1][10][6] email collection setting."""

    NONE = 1
    VERIFIED_GOOGLE_ACCOUNT = 2
    RESPONDER_INPUT = 3


TYPE_LABELS: dict[int, str] = {
    RawItemType.SHORT_ANSWER: "Short Answer",
    RawItemType.PARAGRAPH: "Paragraph",
    RawItemType.MULTIPLE_CHOICE: "Multiple Choice",
    RawItemType.DROPDOWN: "Dropdown",
    RawItemType.CHECKBOXES: "Checkboxes",
    RawItemType.LINEAR_SCALE: "Linear Scale",
    RawItemType.TITLE_DESCRIPTION: "Title & Description",
    RawItemType.GRID: "Grid",
    RawItemType.SECTION_HEADER: "Section Break",
    RawItemType.DATE: "Date",
    RawItemType.TIME: "Time",
    RawItemType.IMAGE: "Image",
    RawItemType.VIDEO: "Video",
    RawItemType.FILE_UPLOAD: "File Upload",
    RawItemType.RATING: "Rating",
}


@dataclass(slots=True)
class FormOption:
    """Selectable option in a Multiple Choice, Dropdown, Checkbox, Scale, Grid, or Rating field."""

    label: str
    is_other: bool = False
    next_page_index: int | None = None  # -1 means submit form immediately

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ValidationRule:
    """Normalized Google Forms response validation rule parsed from sub_entry[4][0]."""

    rule_type: int
    subtype: int
    args: list[str] = field(default_factory=list)
    error_message: str = ""
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class FormField:
    """A single submittable Google Form entry (e.g., entry.12345678 or emailAddress)."""

    entry_id: str  # Numeric ID string (e.g. "2112281434") or "emailAddress"
    key: str  # Prompt key / form key (e.g. "entry.2112281434" or "emailAddress")
    title: str
    row_label: str | None = None
    description: str | None = None
    raw_type: int = RawItemType.SHORT_ANSWER
    type_name: str = "Short Answer"
    page_index: int = 0
    section_title: str | None = None
    required: bool = False
    options: list[FormOption] = field(default_factory=list)
    has_other: bool = False
    is_checkbox_grid: bool = False
    scale_low_label: str | None = None
    scale_high_label: str | None = None
    include_year: bool = True
    include_time: bool = False
    is_duration: bool = False
    validation: ValidationRule | None = None
    prefill_value: str | None = None

    @property
    def display_title(self) -> str:
        if self.row_label:
            return f"{self.title} — {self.row_label}"
        return self.title

    @property
    def is_grid_row(self) -> bool:
        return self.raw_type == RawItemType.GRID

    @property
    def is_file_upload(self) -> bool:
        return self.raw_type == RawItemType.FILE_UPLOAD

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["display_title"] = self.display_title
        return data


@dataclass(slots=True)
class FormPage:
    """Logical section/page of a Google Form."""

    index: int
    section_id: int | None
    title: str
    description: str | None = None
    default_next_page: int = -1  # -1 means submit form after this page
    context_blocks: list[str] = field(default_factory=list)
    fields: list[FormField] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "section_id": self.section_id,
            "title": self.title,
            "description": self.description,
            "default_next_page": self.default_next_page,
            "context_blocks": list(self.context_blocks),
            "fields": [f.to_dict() for f in self.fields],
        }


@dataclass(slots=True)
class FormSchema:
    """Complete parsed representation of a Google Form."""

    source_url: str
    resolved_url: str
    view_url: str
    post_url: str
    title: str
    description: str | None
    confirmation_message: str | None
    email_mode: EmailMode
    fbzx: str
    fvv: str
    partial_response: str
    pages: list[FormPage]
    fields: list[FormField]
    form_kind: str = "google_form"
    custom_meta: dict[str, Any] = field(default_factory=dict)
    blockers: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    unsupported_types: list[int] = field(default_factory=list)

    @property
    def is_blocked(self) -> bool:
        return len(self.blockers) > 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_url": self.source_url,
            "resolved_url": self.resolved_url,
            "view_url": self.view_url,
            "post_url": self.post_url,
            "title": self.title,
            "description": self.description,
            "confirmation_message": self.confirmation_message,
            "email_mode": int(self.email_mode),
            "email_mode_name": self.email_mode.name,
            "fbzx": self.fbzx,
            "fvv": self.fvv,
            "partial_response": self.partial_response,
            "pages": [p.to_dict() for p in self.pages],
            "fields": [f.to_dict() for f in self.fields],
            "form_kind": self.form_kind,
            "custom_meta": dict(self.custom_meta),
            "field_count": len(self.fields),
            "page_count": len(self.pages),
            "blockers": list(self.blockers),
            "warnings": list(self.warnings),
            "unsupported_types": list(self.unsupported_types),
            "is_blocked": self.is_blocked,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FormSchema:
        """Reconstruct a FormSchema from its JSON-serialized dict representation."""
        pages: list[FormPage] = []
        all_fields: list[FormField] = []
        for p in data.get("pages") or []:
            p_fields: list[FormField] = []
            for f in p.get("fields") or []:
                val_raw = f.get("validation")
                val_obj = (
                    ValidationRule(
                        rule_type=int(val_raw["rule_type"]),
                        subtype=int(val_raw["subtype"]),
                        args=[str(a) for a in (val_raw.get("args") or [])],
                        error_message=str(val_raw.get("error_message") or ""),
                        description=str(val_raw.get("description") or ""),
                    )
                    if isinstance(val_raw, dict)
                    else None
                )
                opts = [
                    FormOption(
                        label=str(o.get("label") or ""),
                        is_other=bool(o.get("is_other", False)),
                        next_page_index=o.get("next_page_index"),
                    )
                    for o in (f.get("options") or [])
                ]
                field_obj = FormField(
                    entry_id=str(f["entry_id"]),
                    key=str(f["key"]),
                    title=str(f.get("title") or ""),
                    row_label=f.get("row_label"),
                    description=f.get("description"),
                    raw_type=int(f.get("raw_type", 0)),
                    type_name=str(f.get("type_name") or ""),
                    page_index=int(f.get("page_index", 0)),
                    section_title=f.get("section_title"),
                    required=bool(f.get("required", False)),
                    options=opts,
                    has_other=bool(f.get("has_other", False)),
                    is_checkbox_grid=bool(f.get("is_checkbox_grid", False)),
                    scale_low_label=f.get("scale_low_label"),
                    scale_high_label=f.get("scale_high_label"),
                    include_year=bool(f.get("include_year", True)),
                    include_time=bool(f.get("include_time", False)),
                    is_duration=bool(f.get("is_duration", False)),
                    validation=val_obj,
                    prefill_value=f.get("prefill_value"),
                )
                p_fields.append(field_obj)
                all_fields.append(field_obj)
            pages.append(
                FormPage(
                    index=int(p.get("index", len(pages))),
                    section_id=p.get("section_id"),
                    title=str(p.get("title") or ""),
                    description=p.get("description"),
                    default_next_page=int(p.get("default_next_page", -1)),
                    context_blocks=list(p.get("context_blocks") or []),
                    fields=p_fields,
                )
            )
        return cls(
            source_url=str(data.get("source_url") or ""),
            resolved_url=str(data.get("resolved_url") or ""),
            view_url=str(data.get("view_url") or ""),
            post_url=str(data.get("post_url") or ""),
            title=str(data.get("title") or "Untitled"),
            description=data.get("description"),
            confirmation_message=data.get("confirmation_message"),
            email_mode=EmailMode(int(data.get("email_mode") or EmailMode.NONE)),
            fbzx=str(data.get("fbzx") or ""),
            fvv=str(data.get("fvv") or "1"),
            partial_response=str(data.get("partial_response") or ""),
            pages=pages,
            fields=all_fields,
            form_kind=str(data.get("form_kind") or "google_form"),
            custom_meta=dict(data.get("custom_meta") or {}),
            blockers=list(data.get("blockers") or []),
            warnings=list(data.get("warnings") or []),
            unsupported_types=list(data.get("unsupported_types") or []),
        )
