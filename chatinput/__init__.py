"""YouTube live chat as the Out-of-Sync Computer's input device.

    from chatinput import ChatInput
    from chatinput.fake import StdinSource
    chat = ChatInput(StdinSource()); chat.start()
    job = chat.next_job(timeout=None)    # a compiled program: mem.load(job.image), run from 0
    chat.input_device.read()             # bytes for the IN instruction (from "!in 42")
    chat.next_control()                  # "run" / "pause" / ... or None
"""

from .compiler import Job, compile_job, to_asm
from .core import ChatInput, ChatMessage, InputFIFO
from .parser import Control, Expression, InputByte, Rejected, parse
