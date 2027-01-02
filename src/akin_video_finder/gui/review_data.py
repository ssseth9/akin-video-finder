"""Review data, dismissal state, sorting, and decisions."""

from __future__ import annotations

import contextlib
from collections import Counter
from collections.abc import Sequence
from typing import Any

from akin_video_finder.application.actions import pending_remove_ids
from akin_video_finder.application.analysis import _describe, _member_key
from akin_video_finder.application.exact_match import CLASS_EXACT
from akin_video_finder.application.scan_service import fingerprint_matches
from akin_video_finder.core.models import ScanStatus
from akin_video_finder.core.path_utils import get_path_key
from akin_video_finder.gui.formatting import (
    _count,
    _join_and,
    _pair_key,
    _relative_age,
    _savings_text,
)
from akin_video_finder.gui.window_state import WindowStateMixin


class _ReviewDataMixin(WindowStateMixin):
    """Review data, dismissal state, sorting, and decisions."""

    # ----- data loading -------------------------------------------------

    def reload_data(self: Any, *, defer: bool = False) -> None:
        """Load the latest scan.

        ``defer`` is for application start and scan completion: the review
        page is not built until its tab is opened. Tests and callers that
        immediately inspect the page use the default, which builds it now.
        """
        scan = self.repository.get_latest_scan()
        if not scan:
            # The status line already says "No scan yet" — a second message
            # beside it would repeat the same fact.
            # Render the page anyway: an empty database used to leave the
            # Result tab completely blank, which reads as a broken screen
            self.all_pairs = []
            self._sheet_source: dict[int, int] = {}
            self._sheet_aliases: dict[int, list[int]] = {}
            self.dismissed = set()
            self.dismiss_reasons = {}
            self._result_total_shown = 0
            self._update_tools_counts()
            if defer:
                self._mark_review_dirty()
            else:
                self._rebuild_review_tabs()
            self._update_results_tab_text()
            self._update_last_scan_summary()
            # The folder count still followed the config, so a list that had
            # just been emptied kept saying "1 selected for next scan"
            self._update_db_status()
            return
        self.scan_id = scan["id"]
        self.decisions = self.repository.get_decisions(self.scan_id)
        configured_keys = {get_path_key(r.path) for r in self.config.roots}
        self.files = {
            f["id"]: f
            for root in self.repository.get_all_roots()
            if root["normalized_path_key"] in configured_keys
            for f in self.repository.get_files_for_root(root["id"])
        }

        # Only pairs the matcher actually compared. A transitive link
        # (A–B and B–C) does not invent A–C.
        candidates = [
            c
            for c in self.repository.get_pair_comparisons(self.scan_id)
            if c["classification"] in ("POSSIBLE", "VERY_LIKELY", "EXACT")
            and c["file_a_id"] in self.files
            and c["file_b_id"] in self.files
            and self.files[c["file_a_id"]].get("presence", "present") == "present"
            and self.files[c["file_b_id"]].get("presence", "present") == "present"
        ]
        # Kept unfiltered so a dismissal change can re-filter without
        # re-reading the scan — see reload_dismissals
        self._candidates = candidates
        self._reload_dismissal_sets(candidates)
        self._update_tools_counts()
        self._refilter_pairs()
        self._result_total_shown = len(self.all_pairs)

        # Probe metadata is loaded for the page that is actually rendered,
        # not for every pair in the library. The old one-query-per-file loop
        # ran before the window could appear and dominated launch time on a
        # large review.
        self.probes = {}

        self.cards = {}
        if defer:
            self._mark_review_dirty()
        else:
            self._rebuild_review_tabs()
        self._update_results_tab_text()
        self._update_db_status()
        self._update_last_scan_summary()

        # No preview work here. Sheets are rendered by the scan itself
        # (_on_scan_finished), so a restart or a reload finds them cached;
        # anything still missing is fetched by the card that needs it
        # rather than a background batch the review may never scroll to.

    def reload_dismissals(self: Any) -> None:
        """Re-filter the pairs after a dismissal change, not the whole scan.

        Hiding or restoring a pair cannot change which files the scan
        found or how it compared them, only which pairs the review shows —
        so this re-reads the two dismissal sets and re-filters the candidate
        list the last ``reload_data`` kept. On the reference library that is
        about 0.1 s per burst of clicks instead of 0.23 s, and the pause was
        the thing that made restoring a few hundred pairs a chore.
        """
        if getattr(self, "_candidates", None) is None:
            # Nothing has been loaded yet (or the database has no scan), so
            # there is no candidate list to re-filter
            self.reload_data()
            return
        self._reload_dismissal_sets(self._candidates)
        self._refilter_pairs()
        self._update_tools_counts()
        if getattr(self, "_review_built", False):
            self._rebuild_review_tabs()
        else:
            self._mark_review_dirty()
        self._update_last_scan_summary()

    def _reload_dismissal_sets(self: Any, candidates: Sequence[dict[str, Any]]) -> None:
        """Rebuild the dismissal and content-key sets from the database."""
        # Dismissed matches — permanent, scan-independent
        dismissed_items = self.repository.get_dismissed_items()
        self.dismissed = {(item["key_a"], item["key_b"]) for item in dismissed_items}
        self.dismiss_reasons = {
            (item["key_a"], item["key_b"]): item.get("reason") for item in dismissed_items
        }
        # The same decisions seen through content instead of paths: a pair
        # hidden in one copy of the library must stay hidden in the next
        # copy of it, where the paths differ but the videos do not
        self.dismissed_content = self.repository.get_dismissed_content_pairs()
        # Content removed through the app is suppressed when it comes back
        # under a new name. It is a recommendation, not a file action.
        self.deleted_content_keys = self.repository.get_deleted_content_keys()
        # Content keys are only worth reading when some dismissal was made
        # for contents these files might be copies of
        pair_ids = {fid for c in candidates for fid in (c["file_a_id"], c["file_b_id"])}
        self.content_keys = (
            self.repository.get_content_keys(pair_ids)
            if self.dismissed_content or self.deleted_content_keys
            else {}
        )
        self.exact_hashes = (
            self.repository.get_exact_hashes(pair_ids)
            if any(key.startswith("sha256:") for key in self.deleted_content_keys)
            else {}
        )
        self._content_key_checked = set(self.content_keys)

    def _refilter_pairs(self: Any) -> None:
        """Rebuild ``all_pairs`` from the kept candidates and dismissals."""
        self.all_pairs = [c for c in self._candidates if not self._pair_dismissed(c)]
        self.all_pairs.sort(key=lambda c: -(c["match_fraction"] or 0))
        self._rebuild_sheet_aliases()

    def _rebuild_sheet_aliases(self: Any) -> None:
        """Map byte-identical files to one sheet source.

        Exact copies render the same frames, so one sheet serves every member
        of the group. The map uses all current candidates, including pairs the
        reviewer hid, because hidden copies still show in other pairs.
        """
        parent: dict[int, int] = {}

        def find(node: int) -> int:
            parent.setdefault(node, node)
            while parent[node] != node:
                parent[node] = parent[parent[node]]
                node = parent[node]
            return node

        for comparison in getattr(self, "_candidates", ()):
            if comparison.get("classification") != "EXACT":
                continue
            a, b = comparison["file_a_id"], comparison["file_b_id"]
            if a not in self.files or b not in self.files:
                continue
            parent[find(a)] = find(b)

        groups: dict[int, list[int]] = {}
        for file_id in parent:
            groups.setdefault(find(file_id), []).append(file_id)
        source: dict[int, int] = {}
        aliases: dict[int, list[int]] = {}
        for members in groups.values():
            if len(members) < 2:
                continue
            canonical = min(members)
            aliases[canonical] = sorted(members)
            for file_id in members:
                if file_id != canonical:
                    source[file_id] = canonical
        self._sheet_source = source
        self._sheet_aliases = aliases

    def _sheet_source_id(self: Any, file_id: int) -> int:
        source: dict[int, int] = getattr(self, "_sheet_source", {})
        return int(source.get(file_id, file_id))

    def _sheet_source_row(self: Any, file_row: dict[str, Any]) -> dict[str, Any]:
        source_id = self._sheet_source_id(file_row["id"])
        if source_id == file_row["id"]:
            return file_row
        row: dict[str, Any] = self.files.get(source_id, file_row)
        return row

    def _sheet_alias_ids(self: Any, source_id: int) -> list[int]:
        aliases: dict[int, list[int]] = getattr(self, "_sheet_aliases", {})
        return list(aliases.get(source_id, [source_id]))

    def _update_db_status(self: Any) -> None:
        """Say what the database holds — and how it differs from the list."""
        files = self.repository.get_file_count()
        known = len(self.repository.get_all_roots())
        selected = len(self.config.roots)
        text = (
            f"{_count(files, 'file')} from {_count(known, 'folder')} · "
            f"{_count(selected, 'folder')} selected for the next scan"
        )
        self.db_status.setText(text)
        self.db_status.setToolTip(
            "Folders scanned counts every folder that has been scanned into "
            "this database. Removing a folder from the list stops it being "
            "scanned; its files stay in the database and are still compared, "
            "but pairs involving them are not shown in the review."
        )

    def _update_last_scan_summary(self: Any) -> None:
        """Say when the last scan ran, what it found, and whether it still holds.

        This is the idle content of the one status line. The freshness note
        sits on the same line's right side, marked by a small info dot; a
        transient message takes that side first and the note returns when the
        message clears.
        """
        label = getattr(self, "_last_scan_label", None)
        if label is None:
            return
        notice = getattr(self, "_last_scan_notice", None)
        scan = self.repository.get_latest_scan()
        if not scan:
            label.setToolTip("")
            label.setText("No scan yet — run a scan to find duplicates.")
            self._set_stale_note_visible(False)
            return
        counts = self.repository.get_comparison_counts(scan["id"])
        pairs = sum(counts.get(k, 0) for k in ("EXACT", "VERY_LIKELY", "POSSIBLE"))
        files = scan.get("present_files") or scan.get("total_files") or 0
        status = str(scan.get("status") or "")
        age = f"Last scan {_relative_age(scan.get('start_time'))}"
        if status and status != ScanStatus.COMPLETED.value:
            age += f" ({status})"
        label.setText(f"{age} · {_count(files, 'file')} · {_count(pairs, 'pair')}")
        if not fingerprint_matches(scan.get("config_fingerprint"), self.config):
            label.setToolTip(
                "The scan folders, file types or matching thresholds have "
                "changed since this scan ran. Run a scan again to refresh "
                "the results."
            )
            message = getattr(self, "status_message_label", None)
            self._set_stale_note_visible(not (message is not None and message.text()))
            if notice is not None:
                notice.setToolTip(label.toolTip())
        else:
            label.setToolTip("")
            self._set_stale_note_visible(False)

    def _duration(self: Any, file_id: int) -> float:
        probe = self.probes.get(file_id)
        return float(probe["container_duration"]) if probe and probe["container_duration"] else 0.0

    def _is_decided(self: Any, file_id: int) -> bool:
        """Is there a keep/remove decision for this file?"""
        return bool(self.decisions.get(file_id))

    def _pair_decided(self: Any, comparison: dict[str, Any]) -> bool:
        """Has the reviewer marked either file of this pair?"""
        return bool(
            self._is_decided(comparison["file_a_id"]) or self._is_decided(comparison["file_b_id"])
        )

    def _content_pair_of(
        self: Any, file_a: int, file_b: int, *, refresh: bool = False
    ) -> tuple[str, str] | None:
        """Content-pair key for two files, reading keys it does not hold yet.

        The key map is read once per reload, and only when a dismissal was
        made for some content — a library with nothing hidden pays nothing.
        A pair met later (a dismissal just written, a mirror copy of a pair
        already hidden) is looked up on demand.

        A file with no signature is asked about once, not once per pair: the
        lookup omits it rather than returning a placeholder, so testing the
        map alone re-queried every such file on every comparison — one query
        per pair, per reload, forever. ``_content_key_checked`` remembers
        what has been asked, and is reseeded by every reload so a file that
        gained a signature in a later scan is looked up again.
        """
        if refresh:
            # Something was just written — trust nothing that was cached
            missing = [fid for fid in (file_a, file_b) if fid not in self.content_keys]
        elif self.dismissed_content:
            missing = [
                fid
                for fid in (file_a, file_b)
                if fid not in self.content_keys and fid not in self._content_key_checked
            ]
        else:
            missing = []
        if missing:
            self.content_keys.update(self.repository.get_content_keys(missing))
            self._content_key_checked.update(missing)
        key_a = self.content_keys.get(file_a)
        key_b = self.content_keys.get(file_b)
        if key_a is None or key_b is None:
            return None  # one of them has no signature yet
        return _pair_key(key_a, key_b)

    def _path_key(self: Any, comparison: dict[str, Any]) -> tuple[str, str]:
        """Sorted normalized-path key for a pair comparison."""
        return _pair_key(
            self.files[comparison["file_a_id"]]["normalized_path_key"],
            self.files[comparison["file_b_id"]]["normalized_path_key"],
        )

    def _write_dismissal(
        self: Any, comparison: dict[str, Any], reason: str
    ) -> tuple[str, str, tuple[str, str] | None]:
        """Persist a pair dismissal and mirror it in the in-memory hidden sets."""
        key = self._path_key(comparison)
        content = self.content_pair_for_paths(key[0], key[1])
        self.repository.dismiss_pair(key[0], key[1], reason=reason)
        self.repository.commit()
        self.note_pair_dismissed(comparison, reason=reason)
        return key[0], key[1], content

    def _pair_dismissed(self: Any, comparison: dict[str, Any]) -> bool:
        """Has this pair been hidden — here, or wherever its files also live?

        Hiding a pair records two paths. The same two videos under a
        second copy of the library (a mirror drive, a backup root) are a
        different pair of paths, and used to come back as if nothing had
        been decided; their content keys match, so the decision travels with
        the videos instead of with the disk they are on.
        """
        a = comparison["file_a_id"]
        b = comparison["file_b_id"]
        paths = self._path_key(comparison)
        if paths in self.dismissed:
            return True
        if getattr(self, "deleted_content_keys", None):
            for file_id in (a, b):
                key = self.content_keys.get(file_id)
                if key is not None and key in self.deleted_content_keys:
                    return True
                digest = self.exact_hashes.get(file_id)
                if digest is not None and f"sha256:{digest}" in self.deleted_content_keys:
                    return True
        content = self._content_pair_of(a, b)
        return content is not None and content in self.dismissed_content

    def _hidden_reason(self: Any, comparison: dict[str, Any]) -> str | None:
        """The recorded reason for this pair's own dismissal, if it has one.

        A pair hidden through its contents elsewhere in the library has no
        dismissal row of these two paths, so its reason reads None; callers
        then fall back to a reason-neutral noun.
        """
        reason: str | None = self.dismiss_reasons.get(self._path_key(comparison))
        return reason

    def note_pair_dismissed(
        self: Any, comparison: dict[str, Any], *, reason: str | None = None
    ) -> None:
        """Record a just-written dismissal in the in-memory hidden sets.

        The database is the record; these sets only have to agree with it
        until the next reload, so the pair vanishes from the review the
        moment it is hidden rather than one refresh later — and so does its
        copy in another root. The reason is kept beside the keys so an
        all-hidden empty state can name false positives instead of pairs.
        """
        a = comparison["file_a_id"]
        b = comparison["file_b_id"]
        key = self._path_key(comparison)
        self.dismissed.add(key)
        self.dismiss_reasons[key] = reason
        content = self._content_pair_of(a, b, refresh=True)
        if content is not None:
            self.dismissed_content.add(content)
        # The Tools page carries the hidden count; a hide here must move
        # it now, not at the next full reload.
        self._update_tools_counts()

    def content_pair_for_paths(self: Any, key_a: str, key_b: str) -> tuple[str, str] | None:
        """The content pair two dismissed paths imply, or None if unknown.

        The Hidden matches dialog lists paths, not file ids, so it cannot reach
        ``_content_pair_of``. Read it *before* the dismissal is deleted —
        afterwards there is nothing left tying those two paths to those two
        contents.
        """
        keys = self.repository.get_content_keys_for_path_keys((key_a, key_b))
        content_a = keys.get(key_a)
        content_b = keys.get(key_b)
        if content_a is None or content_b is None:
            return None
        return _pair_key(content_a, content_b)

    def withdraw_dismissal(
        self: Any, key_a: str, key_b: str, content: tuple[str, str] | None
    ) -> None:
        """Undo one dismissal in memory — see :meth:`withdraw_dismissals`."""
        self.withdraw_dismissals([(key_a, key_b, content)])

    def withdraw_dismissals(
        self: Any, withdrawn: list[tuple[str, str, tuple[str, str] | None]]
    ) -> None:
        """Undo dismissals in memory, without re-reading the scan.

        A path pair can be dropped outright — its row left the table. Its
        content pair cannot: several dismissed paths resolve to the same two
        contents (the same videos in a mirror root), so it is withdrawn only
        when no remaining dismissal still implies it. When it does go, every
        root's copy of that pair returns at once, which is why the review is
        re-filtered rather than one box re-shown.

        This is what makes restoring cheap: the candidate list, the content
        keys and the probe map are the ones the last reload kept, so the reads
        are one per content pair and nothing else. A batch rebuilds the review
        once rather than once per row — undoing a few thousand dismissals in
        one go is exactly the case the dialog could not do.

        Callers must delete the rows *before* calling this: the content check
        asks what is left in the table, and a row that has not gone yet would
        keep its own content pair alive.
        """
        if getattr(self, "_candidates", None) is None:
            # Nothing loaded yet — fall back to the reload that does it all
            self.reload_dismissals()
            return
        for key_a, key_b, content in withdrawn:
            key: tuple[str, str] = (key_a, key_b) if key_a <= key_b else (key_b, key_a)
            self.dismissed.discard(key)
            self.dismiss_reasons.pop(key, None)
            if content is not None and not self.repository.content_pair_still_dismissed(*content):
                self.dismissed_content.discard(content)
        self._refilter_pairs()
        self._update_tools_counts()
        if getattr(self, "_review_built", False):
            self._rebuild_review_tabs()
        else:
            self._mark_review_dirty()
        self._update_last_scan_summary()

    def _visible_pairs(self: Any) -> list[dict[str, Any]]:
        """Every pair the last scan compared and did not ignore.

        The length slider is a setting for the next scan, not a filter over
        these rows: moving it must not make pairs the scan already found
        disappear. Keeping one accessor means the review, Compare and the
        scan summary still describe the same list.
        """
        return list(self.all_pairs)

    def _shown_pairs(self: Any) -> list[dict[str, Any]]:
        """Pairs the Result page currently shows — hide-decided plus filters.

        Kept in one place so the savings figure and the page cannot disagree
        about which pairs they are describing. The filters are a view over
        the scan's rows; they never change a stored result.
        """
        hide_decided = getattr(self, "_result_hide_decided", False)
        path_filter = getattr(self, "_result_path_filter", "").strip().casefold()
        min_match = getattr(self, "_result_min_match", 0)
        max_match = getattr(self, "_result_max_match", 100)
        shown: list[dict[str, Any]] = []
        for c in self._visible_pairs():
            if hide_decided and self._pair_decided(c):
                continue
            fraction = c.get("match_fraction") or 0.0
            percent = round(float(fraction) * 100)
            if percent < min_match or percent > max_match:
                continue
            if path_filter:
                file_a = self.files.get(c["file_a_id"], {})
                file_b = self.files.get(c["file_b_id"], {})
                if (
                    path_filter not in str(file_a.get("original_path", "")).casefold()
                    and path_filter not in str(file_b.get("original_path", "")).casefold()
                ):
                    continue
            shown.append(c)
        return shown

    def _sorted_shown_pairs(self: Any) -> list[dict[str, Any]]:
        """Visible pairs in the selected order."""
        pairs: list[dict[str, Any]] = self._shown_pairs()
        sort_key = getattr(self, "_result_sort", "match")
        if sort_key == "size":
            pairs.sort(
                key=lambda c: (
                    -(
                        self.files[c["file_a_id"]].get("size", 0)
                        + self.files[c["file_b_id"]].get("size", 0)
                    )
                )
            )
        elif sort_key == "savings":
            # The conservative saving for a pair: the smaller copy is what
            # removing the redundant side would free if the better copy is
            # the larger one. Sets already handle whole-library savings.
            pairs.sort(
                key=lambda c: (
                    -min(
                        self.files[c["file_a_id"]].get("size", 0),
                        self.files[c["file_b_id"]].get("size", 0),
                    )
                )
            )
        return pairs

    def _pair_keeper(
        self: Any,
        peers: Sequence[tuple[dict[str, Any], dict[str, Any] | None]],
        classification: str | None = None,
    ) -> tuple[int | None, dict[int, list[str]], str | None]:
        """Rank the two files of a single pair.

        Returns the recommended keeper's file id, per-file reasons for the
        removal candidate, and — when the ranking cannot separate the copies —
        a label to show on both cards instead of naming a keeper. Cards present
        the non-keeper as the copy recommended for removal.

        Ranking uses the same keeper key as the rest of the app, so advice
        stays consistent with the metric chips. A key that ties element for
        element means the app has no basis to prefer either copy, so the id
        is ``None``: the first key in iteration order would present an
        accident of the peer list as a judgement. An ``EXACT`` pair ties by
        definition — the bytes are equal, so whatever the probes say, the
        pair is one file twice and either copy can be kept.
        """
        if len(peers) < 2:
            return None, {}, None
        files = {f["id"]: f for f, _p in peers}
        probes = {f["id"]: p for f, p in peers}
        max_d = max((self._duration(fid) for fid in files), default=0.0)
        keys = {
            fid: _member_key(files[fid], probes[fid], max_d, self.config.keeper) for fid in files
        }
        if classification == CLASS_EXACT:
            return None, {}, "Identical"
        first = next(iter(keys.values()))
        if all(key == first for key in keys.values()):
            return None, {}, "Same evidence"
        keeper_id = max(keys, key=lambda k: keys[k])
        reasons = {
            fid: _describe(files[fid], probes[fid], probes[keeper_id], max_d)
            for fid in files
            if fid != keeper_id
        }
        return keeper_id, reasons, None

    def _refresh_savings(self: Any) -> None:
        """Recompute the total after a pair leaves the list without a rebuild.

        Hiding a single pair removes its box and nothing else, so the
        toolbar figure used to keep the hidden pair's space until the next
        full reload — the pair vanished and the number stayed. Recomputing it
        is one union-find pass over the pairs the page already holds.
        """
        label = getattr(self, "_savings_label", None)
        if label is None:
            return
        self._update_savings(self._shown_pairs())

    def _duplicate_sets(self: Any, pairs: list[dict[str, Any]]) -> list[set[int]]:
        """Group the files the shown pairs connect into sets of duplicates.

        A film kept in four copies is six pairs, and its four files are one
        set reachable from one another through those pairs. Union-find,
        because a set arrives as a chain (A–B, B–C) and the second pair only
        joins the first's set once the first is followed.
        """
        parent: dict[int, int] = {}

        def find(fid: int) -> int:
            root = fid
            while parent[root] != root:
                root = parent[root]
            while parent[fid] != root:
                parent[fid], fid = root, parent[fid]
            return root

        for c in pairs:
            for fid in (c["file_a_id"], c["file_b_id"]):
                parent.setdefault(fid, fid)
            root_a, root_b = find(c["file_a_id"]), find(c["file_b_id"])
            if root_a != root_b:
                parent[root_a] = root_b
        sets: dict[int, set[int]] = {}
        for fid in parent:
            sets.setdefault(find(fid), set()).add(fid)
        return list(sets.values())

    def _set_savings(self: Any, members: set[int]) -> int:
        """Bytes freed by a set of duplicates that keeps one copy.

        The copy kept is the one the keeper ranking recommends — the same
        advice the cards carry — so the figure and the badge agree. Sorted
        input so an exact tie between two copies always resolves the same
        way; the same library must not produce two different totals.
        """
        if len(members) < 2:
            return 0
        sizes: dict[int, int] = {
            fid: int(self.files.get(fid, {}).get("size", 0)) for fid in members
        }
        max_d = max((self._duration(fid) for fid in members), default=0.0)
        keeper = max(
            sorted(members),
            key=lambda fid: _member_key(
                self.files.get(fid, {}), self.probes.get(fid), max_d, self.config.keeper
            ),
        )
        return sum(sizes.values()) - sizes.get(keeper, 0)

    def _update_savings(self: Any, pairs: list[dict[str, Any]]) -> None:
        """Space recoverable if every set of duplicates keeps one copy.

        A file is counted once, not once per pair: four copies of a film
        form six pairs, and the per-pair sum this replaced claimed the same
        three redundant copies twice. Each set now contributes everything
        except the copy the keeper ranking recommends, so the figure states
        what deleting the redundant copies would actually free. The high end
        treats every shown pair as real; the low end keeps only the 100 %
        matches, so a page of weak candidates cannot state a guess as fact.
        """
        certain = [c for c in pairs if float(c.get("match_fraction") or 0.0) >= 1.0]
        minimum = sum(self._set_savings(group) for group in self._duplicate_sets(certain))
        maximum = sum(self._set_savings(group) for group in self._duplicate_sets(pairs))
        text = _savings_text(minimum, maximum)
        self._savings_label.setText(text)
        # The icon explains a figure; with no figure it was a lone glyph
        # sitting beside an empty label
        info = getattr(self, "_savings_info", None)
        if info is not None:
            info.setVisible(bool(text))
        dot = getattr(self, "_savings_dot", None)
        if dot is not None:
            dot.setVisible(bool(text))

    def _update_quarantine_button(self: Any) -> None:
        # Same rule the dialog's plan uses — one helper, so the toolbar
        # count and the dialog's list cannot disagree. Counting raw
        # decisions here once promised sixteen files the plan refused;
        # see pending_remove_ids for the failure mode.
        present = {
            fid for fid, row in self.files.items() if row.get("presence", "present") == "present"
        }
        marked = len(pending_remove_ids(self.decisions, present))
        self._marked_count = marked
        self._quarantine_button.setText(f"Marked files {marked}" if marked else "Marked files")
        self._update_review_progress()
        self._sync_review_controls()

    def fully_removed_sets(self: Any, only_paths: set[str] | None = None) -> list[set[int]]:
        """Duplicate sets whose every remaining copy is marked for removal.

        The pair invariant now flips an earlier removal to Keep when the
        second copy is marked, so this should be unreachable from the review.
        It still guards decisions written by an older build (or a hand-edited
        database) before the Actions dialog deletes every copy of a video.
        Uses every pair, not the filtered page: hiding reviewed pairs must not
        change whether a set still has a keeper. ``only_paths`` narrows the
        answer to the files the plan will actually touch, so a set whose other
        copy the safety check skipped is not called out as fully removed.
        """
        present = {
            fid for fid, row in self.files.items() if row.get("presence", "present") == "present"
        }
        pending = set(pending_remove_ids(self.decisions, present))
        if only_paths is not None:
            pending = {
                fid
                for fid in pending
                if (self.files.get(fid) or {}).get("original_path") in only_paths
            }
        if not pending:
            return []
        return [
            group
            for group in self._duplicate_sets(self.all_pairs)
            if len(group) > 1 and group <= pending
        ]

    # ----- decisions & sheets ----------------------------------------------

    def apply_decision(
        self: Any,
        file_id: int,
        decision: str | None,
    ) -> None:
        """Write one file's decision. Nothing else is changed."""
        if decision:
            self.repository.set_decision(self.scan_id, file_id, decision)
        else:
            self.repository.clear_decision(self.scan_id, file_id)
        self.repository.commit()
        self.decisions[file_id] = decision or ""
        self._update_quarantine_button()
        self._update_decision_cards(file_id)

    def _update_decision_cards(self: Any, file_id: int) -> None:
        """Repaint this file's cards and every peer card they sit beside.

        A card's badges read the decisions of *both* halves of its pair, and
        a release repaints the peer before the clicked file's own decision
        is cleared. Updating only the file that changed therefore left the
        keeper's *Recommended* badge hidden after an undo — the released
        peer had already been drawn while the pair still looked decided.
        """
        touched = {file_id}
        for card in self.cards.get(file_id, ()):
            touched.update(getattr(card, "peer_ids", ()))
        for fid in touched:
            decision = self.decisions.get(fid) or None
            for card in self.cards.get(fid, ()):
                # Dialog cards are deleted on navigation — a stale wrapper
                # must not abort mid-decision (repo is already committed)
                with contextlib.suppress(RuntimeError):
                    card.set_decision(decision)

    @staticmethod
    def _pair_class_parts(pairs: list[dict[str, Any]]) -> list[str]:
        """The pair classes present, each counted: "9 very likely duplicates"."""
        counts = Counter(c["classification"] for c in pairs)
        return [
            _count(counts[key], label)
            for key, label in (
                ("EXACT", "exact duplicate"),
                ("VERY_LIKELY", "very likely duplicate"),
                ("POSSIBLE", "possible duplicate"),
            )
            if counts.get(key)
        ]

    @classmethod
    def _pair_class_sentence(cls: Any, pairs: list[dict[str, Any]]) -> str:
        """ "9 very likely duplicates and 28 possible duplicates"."""
        return _join_and(cls._pair_class_parts(pairs))
