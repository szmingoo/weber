"""Capture case configuration and its owned file assets before queueing a run."""
import copy
import shutil
from uuid import uuid4

from app.services.api_test_file_storage import resolve_api_test_file


def copy_snapshot_files(snapshot: dict, run_id: int) -> dict:
    result = copy.deepcopy(snapshot)
    created = []
    try:
        for step in result["steps"]:
            if not step["enabled"]:
                continue
            for field in step["config"].get("form") or []:
                if not isinstance(field, dict) or field.get("type") != "file" or not field.get("enabled", True):
                    continue
                path = field.get("file_path")
                if not path:
                    raise ValueError(f"{step['case_name']}：文件参数尚未上传")
                source = resolve_api_test_file(path)
                destination_path = f"scenario-run-{run_id}/{uuid4().hex}{source.suffix}"
                destination = resolve_api_test_file(destination_path)
                destination.parent.mkdir(parents=True, exist_ok=True)
                created.append(destination)
                shutil.copyfile(source, destination)
                field["file_path"] = destination_path
        return result
    except (ValueError, OSError):
        for file in created:
            file.unlink(missing_ok=True)
        raise ValueError("步骤的上传文件已失效，请在接口用例中重新上传") from None
