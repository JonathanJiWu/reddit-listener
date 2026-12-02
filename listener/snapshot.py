"""`ThreadSnapshot`: a normalized, immutable view of one captured Reddit thread."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

SNAPSHOT_FORMAT = "reddit-listener.snapshot.v1"
CommentState = Literal["ok", "deleted", "removed"]


class Link(BaseModel):
    url: str
    domain: str
    text: str | None = None


class Post(BaseModel):
    id: str
    subreddit: str
    title: str
    author: str
    author_key: str = "OP"
    body_md: str = ""
    text: str = ""
    quote_spans: list[tuple[int, int]] = Field(default_factory=list)
    spoiler_spans: list[tuple[int, int]] = Field(default_factory=list)
    update_spans: list[tuple[int, int]] = Field(default_factory=list)
    links: list[Link] = Field(default_factory=list)
    url: str | None = None  # the link target for link posts
    domain: str | None = None
    is_self: bool = True
    media: str | None = None  # "image", "gallery", "video", "poll", ...
    link_summary: str | None = None
    permalink: str
    flair: str | None = None
    created_utc: float | None = None
    edited: float | None = None
    score: int | None = None
    upvote_ratio: float | None = None
    num_comments: int | None = None
    nsfw: bool = False
    spoiler: bool = False
    locked: bool = False
    archived: bool = False


class Comment(BaseModel):
    id: str
    parent_id: str | None = None  # None means the comment replies to the post
    depth: int = 0
    author: str
    author_key: str
    is_op: bool = False
    score: int | None = None
    score_hidden: bool = False
    created_utc: float | None = None
    edited: float | None = None
    distinguished: str | None = None
    stickied: bool = False
    collapsed: bool = False
    state: CommentState = "ok"
    is_bot: bool = False
    body_md: str = ""
    text: str = ""
    quote_spans: list[tuple[int, int]] = Field(default_factory=list)
    spoiler_spans: list[tuple[int, int]] = Field(default_factory=list)
    update_spans: list[tuple[int, int]] = Field(default_factory=list)
    links: list[Link] = Field(default_factory=list)
    has_code: bool = False
    permalink: str | None = None
    children: list[str] = Field(default_factory=list)
    order: int = 0
    orphan: bool = False

    @property
    def has_content(self) -> bool:
        return self.state == "ok" and bool(self.text.strip())


class MoreStub(BaseModel):
    parent_id: str | None  # None: top level
    kind: Literal["more", "continue"]
    count: int = 0
    children: list[str] = Field(default_factory=list)
    depth: int = 0


class AuthorInfo(BaseModel):
    key: str
    username: str
    is_op: bool = False
    is_bot: bool = False
    deleted: bool = False
    comment_ids: list[str] = Field(default_factory=list)
    total_score: int = 0
    distinguished: str | None = None


class Coverage(BaseModel):
    reported: int | None = None
    captured: int = 0
    with_content: int = 0
    deleted: int = 0
    removed: int = 0
    bots: int = 0
    unexpanded_stubs: int = 0
    unexpanded_comments: int = 0
    continue_threads: int = 0
    orphans: int = 0
    budget_hit: bool = False
    mode: str = "full"
    partial: bool = False
    focus_comment_id: str | None = None
    requests: int | None = None
    errors: list[str] = Field(default_factory=list)


class ThreadSnapshot(BaseModel):
    format: str = SNAPSHOT_FORMAT
    id: str
    post: Post
    comments: dict[str, Comment]
    roots: list[str]
    stubs: list[MoreStub] = Field(default_factory=list)
    authors: dict[str, AuthorInfo] = Field(default_factory=dict)
    captured_at: str
    source: str
    sort: str | None = None
    url: str
    coverage: Coverage
    warnings: list[str] = Field(default_factory=list)

    # ------------------------------------------------------------------ helpers
    def walk(self, start: list[str] | None = None):
        """Depth-first walk in display order, yielding comments."""
        stack = list(reversed(start if start is not None else self.roots))
        while stack:
            cid = stack.pop()
            comment = self.comments.get(cid)
            if comment is None:
                continue
            yield comment
            stack.extend(reversed(comment.children))

    def subtree_ids(self, root_id: str) -> list[str]:
        return [c.id for c in self.walk([root_id])]

    def ancestors(self, comment_id: str) -> list[Comment]:
        """Ancestors from the top-level comment down to the parent (excluding the comment itself)."""
        chain: list[Comment] = []
        seen: set[str] = set()
        current = self.comments.get(comment_id)
        while current is not None and current.parent_id and current.parent_id not in seen:
            seen.add(current.parent_id)
            parent = self.comments.get(current.parent_id)
            if parent is None:
                break
            chain.append(parent)
            current = parent
        return list(reversed(chain))

    def username(self, author_key: str) -> str:
        info = self.authors.get(author_key)
        return info.username if info else author_key

    def comment_url(self, comment_id: str) -> str:
        comment = self.comments.get(comment_id)
        if comment is not None and comment.permalink:
            link = comment.permalink
            return link if link.startswith("http") else f"https://www.reddit.com{link}"
        base = self.post.permalink if self.post.permalink.startswith("http") else \
            f"https://www.reddit.com{self.post.permalink}"
        return f"{base.rstrip('/')}/{comment_id}/" if comment_id != "post" else base
