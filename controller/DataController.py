from .BaseController import BaseController
from fastapi import UploadFile
from models import ResponseSignal
class DataController(BaseController):
    def __init__(self):
        super().__init__()
        self.file_scale=1024*1024  # 1 MB in bytes

    def is_allowed_file(self, file: UploadFile) -> bool:
        if not file.content_type in self.app_settings.File_ALLOWED_TYPES:
            return False,ResponseSignal.FILE_TYPE_NOT_SUPPORTED.value
        if file.size > self.app_settings.File_MAX_SIZE * self.file_scale:
            return False,ResponseSignal.FILE_SIZE_EXCEEDED.value

        return True,ResponseSignal.FILE_VALIDATED_SUCCESS.value