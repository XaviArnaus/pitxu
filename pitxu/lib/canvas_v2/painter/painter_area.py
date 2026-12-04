from __future__ import annotations

import threading

from PIL import Image

from pitxu.lib.canvas_v2.painter.paint_object import BasePaint, FramedPaint


class PainterArea:
    """
    The state of one area of the screen, as the Painter sees it.

    The Painter keeps one of these per queue (see PainterQueue), and loops over them.
    Everything that belongs to a single area goes here, instead of in dicts keyed by the queue name.
    """

    def __init__(
        self,
        name: str,
        layout_position: str,
        exception_loop_commands: list[str] | None = None,
        slows_down_loop: bool = False
    ):
        # The name of the queue (a PainterQueue value).
        self.name: str = name
        # Where this area is in the layout (a DisplayArea value, the key of the area in the layout info).
        self.layout_position: str = layout_position

        # What waits to be painted in this area. The first one is the current one.
        self.paints: list[BasePaint] = []
        # The image that this area is drawn on, the size of its rectangle in the layout.
        # Created when the painting loop starts (see Painter.resume_paint()).
        self.image: Image.Image | None = None
        # The drawing cache: the cache key of the last paint that was drawn here, and its drawing.
        # If the current paint has the same key, the drawing is reused instead of drawn again.
        self.cached_key: str | None = None
        self.cached_image: Image.Image | None = None
        # Goes up every time a new drawing is stored in the cache: two drawings of the area are the same only if they have the same version.
        self.cache_version: int = 0
        # The picture of this area when it has nothing to paint (the empty frame of the layout). Made once, on a first need.
        self.empty_image: Image.Image | None = None
        # What this area contributed to the image of the screen the last time it was composed (see Painter): None if never.
        self.composed_token: tuple | None = None

        # These commands are always drawn in every loop iteration, even if they did not change.
        self.exception_loop_commands: list[str] = list(exception_loop_commands) if exception_loop_commands else []
        # When this area has paints (and the areas that do not slow down have none), the loop slows down to avoid burning the CPU.
        self.slows_down_loop: bool = slows_down_loop

        # Who asked for a final clearing, until the painting loop takes the requests (see the take_*_requests methods).
        #   The names are only there to say it in the logs.
        self.area_clearing_requested_by: list[str] = []
        self.screen_clearing_requested_by: list[str] = []

        # The timers that remove a paint of this area after its maintain time, by the cache key of the paint.
        self.timers: dict[str, threading.Timer] = {}
        # The timers of the paints that wait behind the current one, by their name: (seconds, callback). "Maintain it for N seconds"
        #   means on screen, so they start when the paint becomes the current one (see start_due_timer).
        self.deferred_timers: dict[str, tuple[float, callable]] = {}

        # Where the frames of the current paint are. Only the paints with frames use them (see FramedPaint).
        # The frame being shown, None until the first one is taken.
        self.frame: int | None = None
        # The paint that the frame belongs to. When the current paint is another one, the frames start again.
        self.frame_owner: BasePaint | None = None
        # The last frame was reached: the next one starts again at 0. Kept apart from the frame, so a frame that is not due yet still has a number to show.
        self.restart_frames: bool = False
        # When the next frame is due (time.monotonic()).
        self.next_frame_at: float = 0.0
        # This loop iteration moved to a new frame, and the next one is not scheduled yet.
        self.advanced_frame: bool = False

    # ---- The paints that wait ----

    def current(self) -> BasePaint | None:
        """ The paint that is being painted in this area, if any. """
        return self.paints[0] if len(self.paints) > 0 else None

    def has_paints(self) -> bool:
        return len(self.paints) > 0

    def remove(self, paint: BasePaint, requester: str) -> bool:
        """
        Removes the given paint, but only if it is the current one: it may be that a duplicate
        came in meanwhile, and the paint was already removed.
        Removing it also resets the drawing cache, and registers the final clearing requests that the paint asked for.

        Args:
            requester: The name to register in the clearing requests, to say who asked in the logs.

        Returns:
            bool: True if the paint was the current one and has been removed.
        """
        current = self.current()
        if current is None or current.name != paint.name:
            return False
        self.paints.pop(0)
        # Its maintain timer (see start_timer, keyed by the name of the paint) has nothing left to remove.
        self.cancel_timer(paint.name)
        self.reset_cache()
        self.reset_frames()
        # The one that waited behind it is the current one now: its time on screen starts.
        self.start_due_timer()
        if paint.final_screen_clearing:
            self.request_screen_clearing(requester)
        if paint.final_area_clearing:
            self.request_area_clearing(requester)
        return True

    def remove_waiting(self, paint: BasePaint) -> bool:
        """ Removes a paint that waits behind the current one (the current one is removed with remove()). """
        if self.current() is paint or paint not in self.paints:
            return False
        self.paints.remove(paint)
        self.cancel_timer(paint.name)
        return True

    def drop_duplicates_of_type(self, paint: BasePaint) -> list[BasePaint]:
        """
        Removes the paints that wait with the same command as the given one, because if they were not shown yet,
        there is no point in waiting: the flow already went somewhere else. Useful for scenarios like the init phases,
        when the next phase comes and the previous one was not shown.

        Kept: the other types; the current paint (so the loop iteration in progress is not affected) unless it says
        to be overwritten; and the given paint itself.

        Returns:
            list[BasePaint]: The paints that were dropped, so the caller can log them.
        """
        current = self.current()
        kept: list[BasePaint] = []
        dropped: list[BasePaint] = []
        for item in self.paints:
            if not item.command.matches(paint.command.get()):
                kept.append(item)
            elif current is not None and item.get_cache_key() == current.get_cache_key() and \
                    item.overwrite_current_interaction_with_same_type == False:
                kept.append(item)
            elif item.get_cache_key() == paint.get_cache_key():
                kept.append(item)
            else:
                dropped.append(item)
        self.paints = kept
        # They will never be shown, so their timers have nothing to remove either.
        for item in dropped:
            self.cancel_timer(item.name)
        # The current one may have been among them (it said to be overwritten).
        self.start_due_timer()
        return dropped

    # ---- The drawing cache ----

    def store_in_cache(self, key: str, image: Image.Image):
        self.cached_key = key
        self.cached_image = image
        self.cache_version += 1

    def reset_cache(self):
        self.cached_key = None
        self.cached_image = None

    def matches_cache(self, paint: BasePaint | None) -> bool:
        """
        Is the given paint (None for nothing) the same as the last one that was drawn here?
        Nothing matches nothing; and a paint matches if it has the same cache key.
        """
        if paint is None or self.cached_key is None:
            return paint is None and self.cached_key is None
        return paint.get_cache_key() == self.cached_key

    # ---- The frames ----

    def reset_frames(self):
        """ Forgets the frames: the next paint starts at its first one. """
        self.frame = None
        self.frame_owner = None
        self.restart_frames = False
        self.next_frame_at = 0.0
        self.advanced_frame = False

    def is_multi_frame(self) -> bool:
        """ Is the current paint a sequence of several frames, that loops until it is removed? """
        paint = self.current()
        return isinstance(paint, FramedPaint) and paint.is_multi_frame()

    def frame_for(self, paint: FramedPaint, now: float) -> int:
        """
        The frame to draw for the given paint, in this loop iteration.
        A paint that is new here starts at frame 0. A paint with several frames moves to the next one only when it is due,
        otherwise it keeps the last one (the drawing cache gives it back without drawing again).

        Args:
            now: The current time, time.monotonic().
        """
        if self.frame_owner is not paint:
            self.reset_frames()
            self.frame_owner = paint
        self.advanced_frame = False
        if self.frame is None:
            self.frame = 0
            self.advanced_frame = True
        elif paint.is_multi_frame() and now >= self.next_frame_at:
            self.frame = 0 if self.restart_frames else self.frame + 1
            self.restart_frames = False
            self.advanced_frame = True
        return self.frame

    def finish_frame(self, paint: FramedPaint) -> bool:
        """
        To call after drawing the frame. If it was the last one, the next one will start again at 0.

        Returns:
            bool: True only when the last frame was just reached in this loop iteration, so the caller can log it.
        """
        if paint.is_multi_frame() and self.frame is not None and self.frame >= paint.loop_iterations - 1:
            self.restart_frames = True
            return self.advanced_frame
        return False

    def schedule_next_frame(self, now: float):
        """
        To call once the drawing is flushed: if this area moved to a new frame, the next one is due after the delay of its paint.

        Args:
            now: The current time, time.monotonic().
        """
        paint = self.frame_owner
        if self.advanced_frame and paint is not None and paint.is_multi_frame():
            self.next_frame_at = now + (paint.delay_between_frames or 0.0)
        self.advanced_frame = False

    # ---- The timers ----

    def start_timer(self, key: str, seconds: float, callback: callable):
        """
        Starts a timer that calls the callback after the given seconds, in a thread of its own (so the callback must
        not touch the queues or the canvas, only ask the painting loop to do it).
        A timer with the same key is replaced: a paint with the same key (the idle one repeats every minute) must
        not inherit an older timer, otherwise the old one would remove the new paint too early.
        """
        previous_timer = self.timers.pop(key, None)
        if previous_timer is not None:
            previous_timer.cancel()

        def on_time():
            # Forget this timer, unless a newer one took its key.
            if self.timers.get(key) is timer:
                del self.timers[key]
            callback()

        timer = threading.Timer(seconds, on_time)
        timer.daemon = True
        self.timers[key] = timer
        timer.start()

    def defer_timer(self, key: str, seconds: float, callback: callable):
        """
        Registers the timer of a paint that is about to be added, to start when it is the current one (start_due_timer()).
        A paint that waits behind another one (the answer of a tool behind the speech) has not been on screen yet: if its time
        ran from the moment it was asked for, it would be over when its turn comes, and nothing would take it away.
        """
        self.deferred_timers[key] = (seconds, callback)

    def start_due_timer(self) -> bool:
        """ Starts the timer of the current paint, if it was waiting for its turn. Returns True if it did. """
        current = self.current()
        if current is None:
            return False
        deferred = self.deferred_timers.pop(current.name, None)
        if deferred is None:
            return False
        self.start_timer(current.name, deferred[0], deferred[1])
        return True

    def cancel_timer(self, key: str) -> bool:
        """
        Cancels the timer with the given key, if there is one. Returns True if it did.
        A paint that leaves the area (removed by a flag, replaced by another one, dropped...) must take its timer with it:
        otherwise the timer fires later, when its paint is long gone, and acts on whatever is on screen then.
        """
        self.deferred_timers.pop(key, None)
        timer = self.timers.pop(key, None)
        if timer is None:
            return False
        timer.cancel()
        return True

    def cancel_timers(self) -> list[str]:
        """ Cancels all the timers of this area. Returns their keys, so the caller can log them. """
        keys = list(self.timers.keys())
        for timer in list(self.timers.values()):
            timer.cancel()
        self.timers = {}
        self.deferred_timers = {}
        return keys

    # ---- The final clearing requests ----

    def request_area_clearing(self, requester: str):
        """ The area has to be cleared once the painting loop gets to it. """
        if requester not in self.area_clearing_requested_by:
            self.area_clearing_requested_by.append(requester)

    def request_screen_clearing(self, requester: str):
        """ The whole screen has to be cleared once the painting loop gets to it. """
        if requester not in self.screen_clearing_requested_by:
            self.screen_clearing_requested_by.append(requester)

    def take_area_clearing_requests(self) -> list[str]:
        """ Who asked for the area to be cleared. The requests are consumed: the next call returns nothing. """
        requesters, self.area_clearing_requested_by = self.area_clearing_requested_by, []
        return requesters

    def take_screen_clearing_requests(self) -> list[str]:
        """ Who asked for the screen to be cleared. The requests are consumed: the next call returns nothing. """
        requesters, self.screen_clearing_requested_by = self.screen_clearing_requested_by, []
        return requesters

    # ---- The rules of this area ----

    def is_exception_loop(self, paint: BasePaint) -> bool:
        return paint.command.included_in(self.exception_loop_commands)
