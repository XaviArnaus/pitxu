from pyxavi import Text as PyXaviText
import logging
import re
import unicodedata


# The emojis, as ranges. pyxavi's version builds a regular expression of all the ~4800 emojis the first time it is used: about two
#   seconds of CPU on the Zero and a lot of memory, for a text that only needs to be spoken. This one is built in microseconds.
# It is meant to move to pyxavi's Text, replacing that one.
_EMOJI_REGEXP = re.compile(
    # Keycaps ("1️⃣"): the base character goes with them.
    "[0-9#*]\uFE0F?\u20E3"
    "|["
    "\U0001F000-\U0001FAFF"            # Cards, enclosed symbols, flags, pictographs, emoticons, transport, supplemental symbols
    "\U000E0020-\U000E007F"            # Tags (flags of regions)
    "\u2600-\u27BF"                    # Miscellaneous symbols, dingbats
    "\u2B05-\u2B07\u2B1B\u2B1C\u2B50\u2B55"
    "\u231A\u231B\u2328\u23CF\u23E9-\u23F3\u23F8-\u23FA"
    "\u2194-\u2199\u21A9\u21AA\u2934\u2935"
    "\u24C2\u25AA\u25AB\u25B6\u25C0\u25FB-\u25FE"
    "\u00A9\u00AE\u203C\u2049\u2122\u2139\u3030\u303D\u3297\u3299"
    "\u200D\uFE0F\u20E3"              # Joiner, emoji presentation selector, combining keycap
    "]+"
)


class Text(PyXaviText):

    @staticmethod
    def remove_emojis(text: str) -> str:
        """
        Removes the emojis from the text. Same purpose as pyxavi's `Text.remove_emojis`, without its table of thousands of emojis:
        it works with the Unicode ranges where they live, so it has no start-up cost.
        """
        return _EMOJI_REGEXP.sub("", text)

    @staticmethod
    def split_tables(text: str) -> tuple[str, str]:
        '''
        Splits the Markdown tables from the rest of the text.

        A table row is a line that starts and ends with a pipe, out of a code block (like the Markdown parser reads it).
        The tables are for the screen: the voice does not say them (`text-to-speech.tables`) and the small text area
        does not draw them.

        Args:
            text (str): The text with Markdown.

        Returns:
            tuple[str, str]: The text without the table rows, and the tables alone (one blank line between tables).
                The second one is empty when there is no table.
        '''
        rest, tables = [], []
        in_fence = False
        previous_is_row = False
        for line in (text or "").split("\n"):
            stripped = line.strip()
            if stripped.startswith("```") or stripped.startswith("~~~"):
                in_fence = not in_fence
                rest.append(line)
                previous_is_row = False
                continue
            is_row = (not in_fence) and len(stripped) > 1 and stripped.startswith("|") and stripped.endswith("|")
            if is_row:
                if not previous_is_row and tables:
                    tables.append("")
                tables.append(stripped)
            else:
                rest.append(line)
            previous_is_row = is_row
        return "\n".join(rest).strip(), "\n".join(tables)

    @staticmethod
    def remove_markdown(text:str) -> str:
        '''
        Removes the markdown syntax from text.

        It relies on the Markdown parser, so a lonely "*" or "_" that opens no emphasis (a multiplication, `snake_case`)
        stays as it is. If the parser is not available or fails, it falls back to the basic regular expressions.
        '''
        if text is None or text == "":
            return text

        try:
            # Imported here to not pay for the parser until the first answer.
            from pitxu.lib.utils.markdown_parser import markdown_to_plain_text
            plain_text = markdown_to_plain_text(text)
            # A text made only of syntax (like "**") would end up empty. Better the basic cleaning than nothing.
            if plain_text != "":
                return plain_text
        except Exception as e:
            logging.getLogger(__name__).warning(f"Markdown parser failed removing the syntax, using the basic cleaning: {e}")

        return Text._remove_markdown_with_regex(Text._tables_to_lines(text))

    # The tag the chatbot puts in its answers to tell how the answer feels, like [emotion: sad]
    _EMOTION_TAG = re.compile(r'\[\s*emotion\s*[:=]\s*([^\]\n]*?)\s*\]\s*', re.IGNORECASE)

    @staticmethod
    def extract_emotion_tag(text: str) -> tuple[str, str | None]:
        '''
        Takes the emotion tag out of a text, so it is not shown nor spoken.

        Any tag in the text is removed wherever it is (the chatbot is asked to put it first, but if it did not, it must still not be spoken).
        The label of the first one is returned, in lower case and with no spaces around it.

        Returns:
            tuple[str, str | None]: The text without the tag and the label, None if there is no tag (or the text is not a string).
        '''
        if not isinstance(text, str) or text == "":
            return text, None

        match = Text._EMOTION_TAG.search(text)
        if match is None:
            return text, None

        label = match.group(1).strip().lower() or None
        # The tag usually takes the first line: the answer starts in the next one, without the blanks that were around the tag.
        return Text._EMOTION_TAG.sub("", text).strip(), label

    # A `[key: value]` that is not the emotion tag. The key is a word, like `content` or `resposta`.
    _OTHER_TAG_START = re.compile(r'\[\s*(?!emotion\b)[^\W\d_][\w-]*\s*[:=]', re.IGNORECASE)

    @staticmethod
    def is_wrapped_answer(text: str) -> bool:
        '''
        Whether the whole answer is one `[key: ...]` tag that is not the emotion one, like `[content: ...]`.

        It is a mistake of the chatbot: it writes its answer (or a memory entry) as if it was the emotion tag, and there is
        nothing in it that can be shown nor spoken. A valid emotion tag in front of it is ignored. Brackets that are only part of
        the answer do not count: the tag must open at the start of the text and close exactly at its end.
        '''
        if not isinstance(text, str):
            return False

        rest, _ = Text.extract_emotion_tag(text)
        rest = rest.strip()
        if Text._OTHER_TAG_START.match(rest) is None or not rest.endswith("]"):
            return False

        # The bracket that opens the text has to be the one that closes at the end, not an earlier one.
        depth = 0
        for index, char in enumerate(rest):
            if char == "[":
                depth += 1
            elif char == "]":
                depth -= 1
                if depth == 0:
                    return index == len(rest) - 1
        return False

    @staticmethod
    def strip_stray_tags(text: str) -> str:
        '''
        Takes out the `[key: ...]` tags (not the emotion one) that the chatbot writes at the start of its answer, like
        `[content: The user set the volume.] Done.`, and keeps the answer that follows: nobody should hear them.

        The model copies the look of the tags that it sees (the emotion one, or the context line of the question). Only tags that
        open at the very start of the text count, and each one has to close with its own bracket, so brackets that are part of
        the answer are left alone. If the tags are all there is (nothing follows), the text is returned as it came: that is an
        answer that is not usable, and it is `is_wrapped_answer` who tells it.
        '''
        if not isinstance(text, str):
            return text

        rest = text.lstrip()
        while Text._OTHER_TAG_START.match(rest) is not None:
            depth = 0
            end = None
            for index, char in enumerate(rest):
                if char == "[":
                    depth += 1
                elif char == "]":
                    depth -= 1
                    if depth == 0:
                        end = index
                        break
            if end is None:
                break
            rest = rest[end + 1:].lstrip()

        return rest if rest != "" else text

    @staticmethod
    def markdown_for_speech(text: str, tables: str = "rows") -> str:
        '''
        The text without the markdown syntax, ready to be spoken: no line breaks, and a pause (a full stop)
        between blocks, list items and table rows.

        Args:
            text (str): The text with markdown.
            tables (str): What to do with the tables: "rows" speaks every row as a sentence, "skip" leaves them out.

        If the parser is not available or fails, it falls back to the basic regular expressions.
        '''
        if text is None or text == "":
            return text

        try:
            from pitxu.lib.utils.markdown_parser import markdown_to_speech_text
            speech_text = markdown_to_speech_text(text, tables=tables)
            if speech_text != "":
                return speech_text
        except Exception:
            pass

        # The rows of a table: the separator row (| --- | :---: |) is noise for the voice, the others become their cells in a sentence.
        lines = Text._tables_to_lines(text, speech=True).split("\n")
        return " ".join(Text._remove_markdown_with_regex(" ".join(lines)).split())

    @staticmethod
    def _tables_to_lines(text: str, speech: bool = False) -> str:
        '''
        Table rows (| a | b |) without the table syntax, for the fallback when the parser is not available.
        The separator row (| --- | :---: |) is dropped. The rows become "- a, b" lines, or "a, b." sentences for speech.
        '''
        lines = []
        for line in text.split("\n"):
            stripped = line.strip()
            if len(stripped) > 1 and stripped.startswith("|") and stripped.endswith("|"):
                cells = [cell.strip() for cell in stripped.strip("|").split("|")]
                if all(re.fullmatch(r':?-+:?', cell) for cell in cells if cell):
                    continue
                joined = ", ".join(cell for cell in cells if cell)
                line = joined + "." if speech else "- " + joined
            lines.append(line)
        return "\n".join(lines)

    @staticmethod
    def _remove_markdown_with_regex(text:str) -> str:
        '''
        Removes basic markdown syntax from text, with regular expressions.
        '''
        # Remove headings
        text = re.sub(r'#+ ', '', text)
        # Remove bold and italics
        text = re.sub(r'\*\*|__|\*|_', '', text)
        # Remove inline code
        text = re.sub(r'`', '', text)
        # Remove links but keep the link text
        text = re.sub(r'\[([^\]]+)\]\([^\)]+\)', r'\1', text)
        # Remove images
        text = re.sub(r'!\[([^\]]*)\]\([^\)]+\)', r'\1', text)
        return text

    @staticmethod
    def replace_known_text(text: str, replacements: dict) -> str:
        '''
        Replaces known text patterns with their corresponding characters.
        '''
        for old, new in replacements.items():
            text = text.replace(old.strip(), new.strip())
        return text

    @staticmethod
    def remove_accents(text: str) -> str:
        '''
        Removes accents from characters in the text.
        '''
        nfkd_form = unicodedata.normalize('NFKD', text)
        return ''.join([c for c in nfkd_form if not unicodedata.combining(c)])
    
    @staticmethod
    def remove_punctuation(text: str) -> str:
        '''
        Removes punctuation from the text.
        '''
        return re.sub(r'[^\w\s]', '', text)


class Code:

    CODE_BLOCK_TRIPLE_BACKTICKS = r'[`]{3}'

    @staticmethod
    def text_includes_code(text: str) -> bool:
        """
        Checks if the text of the response includes code snippets.
        This is a very naive implementation that checks for the presence of triple backticks.
        Returns:
            bool: True if the text includes code snippets, False otherwise.
        """
        return text is not None and re.search(Code.CODE_BLOCK_TRIPLE_BACKTICKS, text) is not None
    
    @staticmethod
    def extract_code_from_text(text: str) -> list[str]:
        """
        Extracts code snippets from the text of the response.
        It relies on the presence of triple backticks to identify code blocks, one per line.
        It can handle multiple code blocks in the same text, but it does not handle nested code blocks 
            or code blocks that are not properly closed.

        Returns:
            list[str]: The extracted code snippets, or None if no code snippets are found.
        """

        if text is None:
            return None
        
        outcome = []
        lines = text.split("\n")
        current_code_block_lines = []
        line_is_in_code_block = False
        for line in lines:

            # Check if this line includes triple backticks, which may indicate the start or end of a code block.
            if re.search(Code.CODE_BLOCK_TRIPLE_BACKTICKS, line) is not None:
                # toggle the flag
                line_is_in_code_block = not line_is_in_code_block

                # If there are 2 code blocks in consecutive lines without new line between the triple backticks, like:
                # ```
                # print("Hello World")
                # ```
                # ```
                # print("Hello again")
                # ```
                # we need to reset the current code block lines, as the naive code block extractor will consider that we are still in the same code block.
                if line_is_in_code_block and len(current_code_block_lines) > 0:
                    outcome.append("\n".join(current_code_block_lines))
                    current_code_block_lines = []

                # discard the actual line with the triple backticks, as it is not part of the code.
                continue
            
            if line_is_in_code_block:
                # The current line matches the ticks, append the line into the current code block lines
                current_code_block_lines.append(line)
            else:
                # The current line does not match the ticks:
                #   if we are currently accummulating a code block, dump it into the outcome and reset the current code block lines.
                if len(current_code_block_lines) > 0:
                    outcome.append("\n".join(current_code_block_lines))
                    current_code_block_lines = []
        
        # If we finished the loop and we are still accummulating a code block, dump it into the outcome.
        if len(current_code_block_lines) > 0:
            outcome.append("\n".join(current_code_block_lines))

        return outcome if len(outcome) > 0 else None
    
    @staticmethod
    def remove_all_code_blocks_from_text(text: str) -> str:
        """
        Removes code snippets from the text of the response.
        This is a very naive implementation that removes text between triple backticks.
        """
        outcome = []
        line_is_in_code_block = False
        for line in text.split("\n"):
            matches = re.search(Code.CODE_BLOCK_TRIPLE_BACKTICKS, line)
            if matches is not None:
                line_is_in_code_block = not line_is_in_code_block
                continue
            if not line_is_in_code_block:
                outcome.append(line)
        
        return "\n".join(outcome).strip()
    
    @staticmethod
    def remove_comment_lines_from_code(text: str) -> str:
        """
        Removes comment lines from the extracted code.
        This is a very naive implementation that removes lines starting with # or //.
        """
        if text is None:
            return None
        
        lines = text.split("\n")
        non_comment_lines = [line for line in lines if not line.strip().startswith("#") and not line.strip().startswith("//")]
        return "\n".join(non_comment_lines).strip()
    
    @staticmethod
    def remove_code_language_identifier(text: str) -> str:
        """
        Removes the language identifier from the code block if it exists.
        This is a very naive implementation that removes the first line if it does not contain code.
        """
        if text is None:
            return None
        
        outcome = []
        lines = text.split("\n")
        for line in lines:
            # I've seen some text with 2 code blocks, without new line between the triplebackticks, like:
            # ```python
            # print("Hello World")
            # ``````python
            # print("Hello again")
            # ````
            matches = re.finditer(Code.CODE_BLOCK_TRIPLE_BACKTICKS, line)
            new_line = []
            for match in matches:
                new_line = []
                substring_start = match.start()
                substring_end = match.end()
                new_line.append(line[substring_start:substring_end])
                outcome.append("\n".join(new_line))
            if len(new_line) == 0:
                outcome.append(line)
        
        return "\n".join(outcome).strip()