# Modelos e programas de terceiros

[English](THIRD_PARTY.md)

A licença deste projeto ([LICENSE](LICENSE)) vale só para o código dele. Os modelos de rosto não fazem parte do repositório nem da
imagem do App: cada instalação os baixa de quem os publica, na primeira vez que são usados, e os termos deles valem para quem usa.

## Modelos

Situação consultada em 31/12/2026 na [lista de licenças do uniface](https://yakhyo.github.io/uniface/license-attribution/). Confira os termos atuais antes de usar.

| Modelo | Função | Termos dos pesos |
|---|---|---|
| ArcFace MobileNet e ResNet-50 ([InsightFace](https://github.com/deepinsight/insightface)) | Reconhecer | **Só pesquisa não comercial** |
| SCRFD ([scrfd-pytorch](https://github.com/yakhyo/scrfd-pytorch)) | Procurar rostos | Treinado com o WIDER FACE, **restrito a pesquisa não comercial** |
| RetinaFace ([retinaface-pytorch](https://github.com/yakhyo/retinaface-pytorch)) | Procurar rostos (opcional) | Não confirmados |
| MiniFASNet ([face-anti-spoofing](https://github.com/yakhyo/face-anti-spoofing)) | Prova de vida | Não confirmados |
| HeadPose ([head-pose-estimation](https://github.com/yakhyo/head-pose-estimation)) | Ângulo do rosto | Não confirmados |
| eDifFIQA ([eDifFIQA](https://github.com/LSIbabnikz/eDifFIQA)) | Qualidade do rosto | MIT |
| FaceAttribNet ([Qualcomm AI Hub](https://github.com/qualcomm/ai-hub-models)) | Estado do rosto | BSD-3-Clause, segundo quem publica |
| FairFace ([FairFace](https://github.com/dchen236/FairFace), de Kärkkäinen e Joo, convertido por [fairface-onnx](https://github.com/yakhyo/fairface-onnx)) | Faixa de idade (só no programa do computador) | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/deed.pt-br): exige citar os autores |
| FaceMesh ([MediaPipe](https://github.com/google-ai-edge/mediapipe)) | Malha de 478 pontos | Código Apache-2.0; confira os termos dos pesos |

O programa do computador tem também modelos de demonstração (olhar, pontos do rosto, emoção e idade), que o App não usa e que só são
baixados quando ligados. Os termos deles estão na mesma lista do uniface.

**Na prática:** não use este App com esses modelos em atividade comercial. Uma licença comercial do código, sozinha, não autoriza o uso
comercial dos modelos: isso depende dos donos de cada um.

## Programas incluídos na imagem do App

A imagem tem programas de terceiros, cada um com a própria licença, entre eles Python, Debian, FFmpeg, [uniface](https://github.com/yakhyo/uniface)
(MIT), ONNX Runtime, OpenVINO, OpenCV e o [driver da Intel](https://github.com/intel/compute-runtime). As licenças dos pacotes do Debian
ficam em `/usr/share/doc`, dentro da imagem.
