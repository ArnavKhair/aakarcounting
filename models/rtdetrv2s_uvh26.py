"""RT-DETRv2-S trained on UVH-26 (AIM@IISc): the same 14 Indian vehicle types
as YOLOv11-S (UVH-26), from a network that scored higher on every one of them
in the team's own tests (arXiv 2511.02563, table 6).

Not used by the app yet: it is being compared in tools/compare_models.py, and
needs the transformers package, which is not in requirements.txt.
"""
from models._rtdetr import RTDetrModel

DISPLAY_NAME = "RT-DETRv2-S (UVH-26)"

# In the order of uvh_classes.txt in the model's repository.
CLASSES = [
    "Hatchback", "Sedan", "SUV", "MUV", "Bus", "Truck", "Three-wheeler", "Two-wheeler",
    "LCV", "Mini-bus", "Tempo-traveller", "Bicycle", "Van", "Others",
]


def create(**options):
    return RTDetrModel(
        repo_id="iisc-aim/UVH-26",
        filename="weights/RT-DETRv2-S/UVH-26-MV-RT-DETRv2-S.pth",
        model_name=DISPLAY_NAME,
        local_name="rtdetrv2s_uvh26.pt",
        classes=CLASSES,
        **options,
    )
