# Third-party models and software

[Português](TERCEIROS.md)

The license of this project ([LICENSE](LICENSE)) covers only its own code. The face models are not part of the repository or of the App image:
each installation downloads them from whoever publishes them, the first time they are used, and their terms apply to whoever uses them.

## Models

Checked on 2026-12-31 against the [uniface license list](https://yakhyo.github.io/uniface/license-attribution/). Check the current terms before use.

| Model | Purpose | Terms of the weights |
|---|---|---|
| ArcFace MobileNet and ResNet-50 ([InsightFace](https://github.com/deepinsight/insightface)) | Recognize | **Non-commercial research only** |
| SCRFD ([scrfd-pytorch](https://github.com/yakhyo/scrfd-pytorch)) | Detect faces | Trained on WIDER FACE, **restricted to non-commercial research** |
| RetinaFace ([retinaface-pytorch](https://github.com/yakhyo/retinaface-pytorch)) | Detect faces (optional) | Not confirmed |
| MiniFASNet ([face-anti-spoofing](https://github.com/yakhyo/face-anti-spoofing)) | Liveness check | Not confirmed |
| HeadPose ([head-pose-estimation](https://github.com/yakhyo/head-pose-estimation)) | Face angle | Not confirmed |
| eDifFIQA ([eDifFIQA](https://github.com/LSIbabnikz/eDifFIQA)) | Face quality | MIT |
| FaceAttribNet ([Qualcomm AI Hub](https://github.com/qualcomm/ai-hub-models)) | Face state | BSD-3-Clause, according to the publisher |
| FairFace ([FairFace](https://github.com/dchen236/FairFace), by Kärkkäinen and Joo, converted by [fairface-onnx](https://github.com/yakhyo/fairface-onnx)) | Age range (desktop program only) | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/): the authors must be credited |
| FaceMesh ([MediaPipe](https://github.com/google-ai-edge/mediapipe)) | 478-point mesh | Code under Apache-2.0; check the terms of the weights |

The desktop program also has demonstration models (gaze, face landmarks, emotion and age). The App does not use them, and they are only
downloaded when turned on. Their terms are in the same uniface list.

**In practice:** do not use this App with these models in a commercial activity. A commercial license for the code does not, by itself, allow
commercial use of the models: that depends on the owners of each one.

## Software included in the App image

The image contains third-party software, each under its own license, including Python, Debian, FFmpeg, [uniface](https://github.com/yakhyo/uniface)
(MIT), ONNX Runtime, OpenVINO, OpenCV and the [Intel driver](https://github.com/intel/compute-runtime). The licenses of the Debian packages
are in `/usr/share/doc`, inside the image.
