# FlowTrack

### Controlling Edit-Signal Execution in Inversion-Free Flow Video Editing

[Project page](https://crychic-sakiko-togawa-214.github.io/FlowTrack/) ·
[Code](https://github.com/CRYCHIC-Sakiko-Togawa-214/FlowTrack)

FlowTrack is a training-free, inversion-free video editing method built on Wan2.1.
It carries the edit signal across denoising steps and uses a support-aware execution
cost to control where that signal is applied.

This repository contains the method implementation and inference entry point.

## Installation

Use Python 3.10+ on Linux with an NVIDIA GPU. Create an environment, install a
CUDA-compatible PyTorch/torchvision pair from [PyTorch](https://pytorch.org/get-started/locally/),
then install the remaining dependencies:

```bash
git clone --depth 1 https://github.com/CRYCHIC-Sakiko-Togawa-214/FlowTrack.git
cd FlowTrack
conda create -n flowtrack python=3.11 -y
conda activate flowtrack
# Install matching CUDA-enabled torch and torchvision for your machine.
pip install -r requirements.txt
```

The supported model is **Wan2.1 T2V 1.3B**. Download the checkpoint from
[Wan-AI/Wan2.1-T2V-1.3B](https://huggingface.co/Wan-AI/Wan2.1-T2V-1.3B) and retain
its original directory layout. Point `--ckpt_dir` at that directory; the model
weights are not bundled in this repository.

The main attention path falls back to PyTorch SDPA. FlashAttention and `xfuser`
are optional extensions for compatible attention and multi-GPU configurations;
install them separately if using those paths. Prompt expansion requires its
corresponding model or service, and is disabled by default.

## Video editing

```bash
mkdir -p outputs
python edit.py \
  --task t2v-1.3B \
  --size '832*480' \
  --ckpt_dir /path/to/Wan2.1-T2V-1.3B \
  --video_dir /path/to/videos \
  --video_name example.mp4 \
  --prompt 'A description of the source video.' \
  --tgt_prompt 'A description of the desired edited video.' \
  --save_file outputs/edited.mp4 \
  --base_seed 42 \
  --use_flowtrack true \
  --flowtrack_lambda 0.20
```

Single-video mode reads up to 41 frames and resizes to `832*480` (default) or
`480*832`. It repeats the last frame when needed to reach a length of `4n+1`
and removes the padding after decoding. Use dataset mode for source-resolution
evaluation.

### Dataset mode

Prepare a JSON list of editing records. `video_name` omits the `.mp4` extension:

```json
[
  {
    "video_name": "example",
    "source_prompt": "A description of the source video.",
    "target_prompt": "A description of the desired edited video."
  }
]
```

```bash
python edit.py \
  --task t2v-1.3B --size '832*480' \
  --ckpt_dir /path/to/Wan2.1-T2V-1.3B \
  --FiVE_dataset_json /path/to/edit1_prompts.json \
  --data_dir /path/to/source-videos \
  --save_dir outputs \
  --base_seed 42 --use_flowtrack true --flowtrack_lambda 0.20
```

Dataset mode reads `<data_dir>/<video_name>.mp4`. It uses source FPS and frame count,
rounds spatial dimensions down to multiples of 16 if required, pads the model input
to `4n+1` frames, and crops saved output back to the original count. Existing output
files are skipped. Filters include `--video_names`, `--indices`, `--start_index`,
`--max_items`, `--num_shards`, and `--shard_id`.

### Method options

| Option | Default | Purpose |
| --- | --- | --- |
| `--flowtrack_lambda` | `0.20` | Strength of causal edit-signal memory |
| `--flowtrack_kappa` | `30` | Sharpness of the sigmoid around the Otsu threshold |
| `--flowtrack_state_mode` | `otsu` | State cost: `otsu`, `none`, or `uniform` |
| `--flowtrack_memory_mode` | `pre` | Pre-execution memory; `none` for the ablation |
| `--flowtrack_log_stats` | `false` | Record controller diagnostics |
| `--skip_timesteps` | `16` | Initial steps skipped by the CLI, must be less than `--sample_steps` |
| `--sample_steps` | `50` | Denoising steps |
| `--sample_shift` | `5.0` | Flow sampling shift |

### Reproducing the controller ablations

Keep `--use_flowtrack true --flowtrack_memory_mode pre` and use the same input,
prompt pair, seed, guidance and schedule across runs. Give each run a distinct
output directory because dataset mode skips existing videos.

| Execution rule | `--flowtrack_lambda` | `--flowtrack_state_mode` | Solver input |
| --- | --- | --- | --- |
| Direct execution | `0` | `none` | Raw guided velocity difference |
| Causal direction only | `0.20` | `none` | Carried direction |
| Support only | `0` | `otsu` | Soft support times the raw difference |
| FlowTrack | `0.20` | `otsu` | Soft support times the carried direction |

Each step uses the current scheduler sigma and the same noise for both branches.
The initial direction is zero. Later steps retain the direction before attenuation.
The controller spatially averages the channel mean of the absolute raw difference
with a zero-padded 3×3 kernel, then computes one 256-bin Otsu threshold over the
whole video. A pooled range of at most `1e-12` gives unit support. For the
sharpness study, set `--flowtrack_kappa` to `10`, `20`, `30`, `40` or `60`.

`--flowtrack_memory_mode none` sets the effective memory strength to zero.
`--use_flowtrack false` alone selects direct execution. To use the legacy
proximal controller, also set `--use_traj_prox true`. The `uniform` cost option
is an additional experiment outside the four rows above.

With `--flowtrack_log_stats true`, the log includes the L2 norm of the change
in implied displacement, direction variation and response leakage per step.
Direction variation is undefined on the first step and for zero-energy pairs.
These are absolute diagnostics. The paper reports aggregates relative to Direct
execution. The benchmark data, evaluation tools and model weights are separate.

### CPU tests

Run `python -m unittest discover -s tests -v` with PyTorch, NumPy, diffusers and
tqdm installed. The tests use synthetic velocities with the repository's UniPC
and DPM++ schedulers. No model checkpoint or GPU is needed.

## Code structure

```text
edit.py                 # Single-video and dataset editing entry point
wan/text2video.py       # Wan pipeline and FlowTrack execution controller
wan/configs/            # Model and sampling configuration
wan/modules/            # Backbone, text encoder, and VAE
wan/utils/              # Solvers, I/O, and prompt utilities
wan/distributed/        # Optional distributed inference support
requirements.txt
```

## Acknowledgements

The backbone implementation is adapted from [Wan2.1](https://github.com/Wan-Video/Wan2.1).
Its Apache 2.0 license is retained in [wan/LICENSE.txt](wan/LICENSE.txt).
Publication metadata and a BibTeX entry will be added when the paper is publicly available.
