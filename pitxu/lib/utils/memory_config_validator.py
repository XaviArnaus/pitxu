from pyxavi import Config

import copy
import logging
import numbers


class MemoryConfigValidator:
    """
    Checks the values of the memory (and database) settings.

    A value that is not valid is reported in the log and replaced by its default: a typo in a YAML file must not
    stop the application nor fail at the worst moment (the nightly consolidation).
    A setting that is not in the config is not an error: the code has its own default for it.

    A Config is never changed once it exists. So:
      - `validate()` only reports.
      - `sanitized()` reports and gives the Config to use: the same one when everything is valid, or a new one with the
        defaults in place of what was not. It is called once, at load time (`runner.initialize()`), before any
        other class gets the Config. Every process has its own copy of it, and takes it from there.
    """

    @staticmethod
    def _is_number(value) -> bool:
        return isinstance(value, numbers.Real) and not isinstance(value, bool)

    @staticmethod
    def _is_int(value) -> bool:
        return isinstance(value, int) and not isinstance(value, bool)

    @classmethod
    def _rules(cls) -> list[tuple]:
        """ (key, default, what it must be, predicate). The predicate gets a value that is not None. """
        number = cls._is_number
        integer = cls._is_int
        boolean = lambda v: isinstance(v, bool)
        text = lambda v: isinstance(v, str) and v.strip() != ""
        return [
            ("memory.summarize_at_end_conversation", True, "True or False", boolean),
            ("memory.summarize_on_close", True, "True or False", boolean),
            ("memory.min_user_turns", 1, "an integer, 0 or more", lambda v: integer(v) and v >= 0),
            ("memory.summarization.close_timeout_seconds", 45, "a number of seconds above 0", lambda v: number(v) and v > 0),
            ("memory.summarization.retries", 3, "an integer, 1 or more", lambda v: integer(v) and v >= 1),
            ("memory.summarization.backoff_seconds", 2, "a number of seconds, 0 or more", lambda v: number(v) and v >= 0),
            ("memory.summarization.request_timeout_seconds", 20, "a number of seconds above 0", lambda v: number(v) and v > 0),
            ("memory.summarization.max_total_seconds", 40, "a number of seconds above 0", lambda v: number(v) and v > 0),
            ("memory.summarization.include_current_date", True, "True or False", boolean),
            ("memory.summarization.fallback_save_raw", True, "True or False", boolean),
            ("memory.summarization_model", "gemini-3.1-flash-lite", "a model name", text),
            ("memory.consolidation_model", "gemini-3.1-flash-lite", "a model name", text),
            ("memory.search.max_results", 8, "an integer, 1 or more", lambda v: integer(v) and v >= 1),
            ("memory.short_term.retention_days", 14, "a number of days, 0 or more", lambda v: number(v) and v >= 0),
            ("night_tasks.hour", 3, "an integer between 0 and 23", lambda v: integer(v) and 0 <= v <= 23),
            ("night_tasks.minute", 0, "an integer between 0 and 59", lambda v: integer(v) and 0 <= v <= 59),
            ("memory.consolidation.enabled", True, "True or False", boolean),
            ("memory.consolidation.defer_minutes", 10, "a number of minutes above 0", lambda v: number(v) and v > 0),
            ("memory.consolidation.max_defer_hours", 3, "a number of hours, 0 or more", lambda v: number(v) and v >= 0),
            ("memory.consolidation.startup_catchup", True, "True or False", boolean),
            ("memory.consolidation.startup_delay_seconds", 300, "a number of seconds, 0 or more", lambda v: number(v) and v >= 0),
            ("memory.consolidation.overdue_hours", 26, "a number of hours above 0", lambda v: number(v) and v > 0),
            ("memory.consolidation.batch_size", 10, "an integer, 1 or more", lambda v: integer(v) and v >= 1),
            ("memory.consolidation.max_candidates", 60, "an integer, 1 or more", lambda v: integer(v) and v >= 1),
            ("memory.consolidation.max_attempts", 5, "an integer, 1 or more", lambda v: integer(v) and v >= 1),
            ("memory.consolidation.backup_before", True, "True or False", boolean),
            ("memory.consolidation.backups_keep", 3, "an integer, 1 or more", lambda v: integer(v) and v >= 1),
            ("memory.consolidation.lock_ttl_seconds", 7200, "a number of seconds above 0", lambda v: number(v) and v > 0),
            ("memory.consolidation.dry_run", False, "True or False", boolean),
            ("memory.consolidation.retries", 3, "an integer, 1 or more", lambda v: integer(v) and v >= 1),
            ("memory.consolidation.backoff_seconds", 5, "a number of seconds, 0 or more", lambda v: number(v) and v >= 0),
            ("memory.consolidation.request_timeout_seconds", 60, "a number of seconds above 0", lambda v: number(v) and v > 0),
            ("memory.consolidation.max_total_seconds", 180, "a number of seconds above 0", lambda v: number(v) and v > 0),
            ("lists.cleanup.enabled", True, "True or False", boolean),
            ("lists.cleanup.done_after_days", 14, "an integer, 1 or more", lambda v: integer(v) and v >= 1),
            ("lists.cleanup.trash_after_days", 30, "an integer, 1 or more", lambda v: integer(v) and v >= 1),
            ("lists.translation.enabled", True, "True or False", boolean),
            ("lists.translation.batch_size", 30, "an integer, 1 or more", lambda v: integer(v) and v >= 1),
            ("lists.translation.model", "gemini-3.1-flash-lite", "a model name, or empty", lambda v: isinstance(v, str)),
            ("lists.translation.retries", 3, "an integer, 1 or more", lambda v: integer(v) and v >= 1),
            ("lists.translation.backoff_seconds", 5, "a number of seconds, 0 or more", lambda v: number(v) and v >= 0),
            ("lists.translation.request_timeout_seconds", 60, "a number of seconds above 0", lambda v: number(v) and v > 0),
            ("lists.translation.max_total_seconds", 180, "a number of seconds above 0", lambda v: number(v) and v > 0),
            ("reminders.keep_announced_days", 7, "an integer, 0 or more", lambda v: integer(v) and v >= 0),
            ("reminders.screen_hold_seconds", 5, "a number of seconds, 0 or more", lambda v: number(v) and v >= 0),
            ("reminders.late_after_minutes", 2, "a number of minutes, 0 or more", lambda v: number(v) and v >= 0),
            ("reminders.very_old_after_hours", 24, "a number of hours above 0", lambda v: number(v) and v > 0),
            ("reminders.client_max_age_hours", 24, "a number of hours above 0", lambda v: number(v) and v > 0),            ("chatbot.memory_autonomy", True, "True or False", boolean),
            ("database.sqlite.auto_migrate", True, "True or False", boolean),
            ("database.sqlite.backups_keep", 5, "an integer, 1 or more", lambda v: integer(v) and v >= 1),
            ("database.sqlite.wal", True, "True or False", boolean),
            ("database.sqlite.busy_timeout_seconds", 30, "a number of seconds above 0", lambda v: number(v) and v > 0),
        ]

    # The longest the closing may take: the TimeoutStopSec of config/system/pitxu.service.
    SYSTEMD_STOP_TIMEOUT_SECONDS = 120

    @classmethod
    def validate(cls, config: Config, logger: logging.Logger = None) -> list[str]:
        """
        Checks the settings and returns the messages (also logged as warnings). The Config is not changed.
        """
        return cls._inspect(config, logger)[0]

    @classmethod
    def sanitized(cls, config: Config, logger: logging.Logger = None) -> Config:
        """
        The Config to use: the given one if all is valid, otherwise a new one where what was not valid has its default.
        The messages are logged as warnings. The given Config is not changed.
        """
        _, replacements = cls._inspect(config, logger)
        if not replacements:
            return config
        content = copy.deepcopy(config.get_all())
        for key, value in replacements.items():
            node, parts = content, key.split(".")
            for part in parts[:-1]:
                node = node.setdefault(part, {})
            node[parts[-1]] = value
        return Config(params=content)

    @classmethod
    def _inspect(cls, config: Config, logger: logging.Logger = None) -> tuple[list[str], dict]:
        """ (messages, replacements): what is wrong, and the values (by dotted key) that would replace what can be replaced. """
        messages = []
        replacements = {}

        def effective(key: str):
            """ What the setting is once the replacements are in. """
            return replacements[key] if key in replacements else config.get(key)

        def report(message: str):
            messages.append(message)
            if logger is not None:
                logger.warning("🟠 Config: " + message)

        for key, default, description, is_valid in cls._rules():
            value = config.get(key)
            if value is None or is_valid(value):
                continue
            report(f"[{key}] is {value!r}, it must be {description}. Using the default: {default!r}.")
            replacements[key] = default

        supported = config.get("app.supported_languages") or []
        fallback_language = "en" if "en" in supported or not supported else supported[0]
        legacy = config.get("memory.legacy_entries_language")
        if legacy is not None and supported and legacy not in supported:
            report(f"[memory.legacy_entries_language] is {legacy!r}, it must be one of {supported}. Using {fallback_language!r}.")
            replacements["memory.legacy_entries_language"] = fallback_language

        # Settings that moved: the old ones are not read any more.
        for old_key, new_key in (("memory.consolidation.hour", "night_tasks.hour"),
                                 ("memory.consolidation.minute", "night_tasks.minute")):
            if config.get(old_key) is not None:
                report(f"[{old_key}] is not used any more: the consolidation runs with the night tasks, at [{new_key}] "
                       "(main.yaml). Remove it.")

        # Without a default that can replace them: only reported.
        for key in ("memory.consolidation.prompt", "memory.consolidation.translation_prompt", "lists.translation.prompt"):
            value = config.get(key)
            if value is not None and (not isinstance(value, str) or "%s" not in value):
                report(f"[{key}] must be a text with a %s where the data goes. It will not work until it is fixed.")

        # The reminders: "very old" must come after "late", otherwise nothing is just late.
        late = effective("reminders.late_after_minutes")
        very_old = effective("reminders.very_old_after_hours")
        if cls._is_number(late) and cls._is_number(very_old) and late >= very_old * 60:
            report(f"[reminders.late_after_minutes] is {late} and [reminders.very_old_after_hours] is {very_old}: "
                   "a reminder is very old before it is late, so the late wording is never used.")

        close_timeout = effective("memory.summarization.close_timeout_seconds")
        if close_timeout is not None and cls._is_number(close_timeout) and close_timeout > cls.SYSTEMD_STOP_TIMEOUT_SECONDS - 20:
            report(f"[memory.summarization.close_timeout_seconds] is {close_timeout}: it leaves less than 20 seconds of the "
                   f"{cls.SYSTEMD_STOP_TIMEOUT_SECONDS} that systemd gives to stop. The summary may be cut, "
                   "and then it is kept for the nightly consolidation.")

        return messages, replacements
