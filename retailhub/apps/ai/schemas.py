from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

MECHANIC_TYPES = ("percent_off", "extra_percent_off", "amount_off", "gift", "member_offer", "other")


class Mechanic(BaseModel):
    """One part of an offer, e.g. "extra 10% off when buying 2" (system design 7.2)."""

    type: str
    value: float | None = None
    unit: str | None = None
    is_up_to: bool = False
    scope: str | None = None
    condition: str | None = None

    @field_validator("type", mode="before")
    @classmethod
    def known_type(cls, value):
        # An unexpected type shouldn't fail the whole offer; the rule engine treats "other" as not comparable.
        return value if value in MECHANIC_TYPES else "other"


class StandardizeOutput(BaseModel):
    """POP copy for one offer (system design 7.2, POP rules in docs/POP指令.docx)."""

    standardized_cn: str = ""  # top line of the POP
    standardized_en: str = ""  # bottom line of the POP, upper case
    mechanics: list[Mechanic] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    ambiguities: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)  # dates and internal remarks taken out of the copy
    promote: bool = True  # False for offers marked 不宣传: compared YoY, never printed on a POP
    is_offer: bool = True  # False for TBD, store closed, renovation...

    @model_validator(mode="after")
    def offer_has_copy(self):
        if self.is_offer and not (self.standardized_cn.strip() and self.standardized_en.strip()):
            raise ValueError("an offer needs both standardized_cn and standardized_en")
        return self


class CompareOutput(BaseModel):
    result: Literal["stronger", "similar", "weaker"]
    reason: str = Field(min_length=1)
    confidence: Literal["high", "low"]


REVIEW_FIXES = ("move_top_down", "move_bottom_up", "narrower", "text_smaller", "text_larger", "logo_smaller", "logo_larger")


class ReviewProblem(BaseModel):
    """Something the model sees on a trial page of a POP template (system design 8.1), and the one
    change on the trial page that would help (fix; "none": only the PowerPoint file can)."""

    page: int = Field(ge=0, le=20)  # a trial page; 0: the sample page
    level: Literal["需要改", "可以看看"]
    where: str = ""
    problem: str = Field(min_length=1)
    fix: str = "none"

    @field_validator("fix", mode="before")
    @classmethod
    def known_fix(cls, value):
        return value if value in REVIEW_FIXES else "none"


class ReviewOutput(BaseModel):
    problems: list[ReviewProblem] = Field(default_factory=list)
    overall: str = ""
