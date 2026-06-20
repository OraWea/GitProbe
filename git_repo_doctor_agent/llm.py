from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


class LocalQwenUnavailable(RuntimeError):
    """Raised when the local Qwen model cannot be loaded or used."""


@dataclass
class LocalQwenClient:
    """Tiny text-generation wrapper around the local Qwen2-VL model folder."""

    model_path: Path
    max_new_tokens: int = 768

    def __post_init__(self) -> None:
        self.model_path = self.model_path.expanduser().resolve()
        self._model = None
        self._processor = None
        self._torch = None
        self._device = None

    def _load(self) -> None:
        if self._model is not None and self._processor is not None:
            return

        if not self.model_path.exists():
            raise LocalQwenUnavailable(f"Local Qwen model path does not exist: {self.model_path}")

        try:
            import torch
            from transformers import AutoProcessor, Qwen2VLForConditionalGeneration
        except Exception as exc:  # pragma: no cover - depends on local ML environment
            raise LocalQwenUnavailable(f"Missing local Qwen dependencies: {exc}") from exc

        self._torch = torch
        self._device = "cuda" if torch.cuda.is_available() else "cpu"
        dtype = torch.float16 if self._device == "cuda" else torch.float32

        try:
            self._processor = AutoProcessor.from_pretrained(
                str(self.model_path),
                local_files_only=True,
            )
            self._model = Qwen2VLForConditionalGeneration.from_pretrained(
                str(self.model_path),
                torch_dtype=dtype,
                local_files_only=True,
            )
            self._model.to(self._device)
            self._model.eval()
        except Exception as exc:  # pragma: no cover - model loading is integration behavior
            raise LocalQwenUnavailable(f"Failed to load local Qwen model: {exc}") from exc

    def generate(self, system_prompt: str, user_prompt: str) -> str:
        self._load()
        assert self._processor is not None
        assert self._model is not None
        assert self._torch is not None

        messages = [
            {
                "role": "system",
                "content": [{"type": "text", "text": system_prompt}],
            },
            {
                "role": "user",
                "content": [{"type": "text", "text": user_prompt}],
            },
        ]
        text = self._processor.apply_chat_template(
            messages,
            tokenize=False,
            add_generation_prompt=True,
        )
        inputs = self._processor(
            text=[text],
            images=None,
            videos=None,
            padding=True,
            return_tensors="pt",
        )
        inputs = inputs.to(self._device)

        with self._torch.inference_mode():
            generated_ids = self._model.generate(
                **inputs,
                max_new_tokens=self.max_new_tokens,
                do_sample=False,
            )

        trimmed_ids = [
            output_ids[len(input_ids) :]
            for input_ids, output_ids in zip(inputs.input_ids, generated_ids)
        ]
        return self._processor.batch_decode(
            trimmed_ids,
            skip_special_tokens=True,
            clean_up_tokenization_spaces=False,
        )[0].strip()
