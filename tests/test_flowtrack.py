"""CPU checks for the paper's execution law and the Wan editing loop."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import torch

from wan import WanT2V, text2video


class ControllerTests(unittest.TestCase):
    def test_four_ablations_and_memory_before_attenuation(self):
        raw = torch.tensor([[[[2., -2.]]]])
        previous = torch.tensor([[[[-4., 4.]]]])
        gate = torch.tensor([[[[0., 0.25]]]])
        carried = torch.tensor([[[[1., -1.]]]])
        for lam, support, direction in [
            (0., None, raw), (0.2, None, carried),
            (0., gate, raw), (0.2, gate, carried),
        ]:
            with self.subTest(lam=lam, support=support):
                output, memory = WanT2V._solve_flowtrack_control(
                    raw, prev_control=previous, flowtrack_lambda=lam,
                    flowtrack_state_mode="none" if support is None else "otsu",
                    support=support, return_pre_control=True,
                )
                torch.testing.assert_close(memory, direction)
                expected = direction if support is None else direction * gate
                torch.testing.assert_close(output, expected)

    def test_support_only_and_zero_memory_alias(self):
        raw = torch.full((2, 2, 5, 5), 0.001)
        raw[:, 1, 1:4, 1:4] = 2.
        output = WanT2V._solve_flowtrack_control(raw, flowtrack_lambda=0.)
        self.assertLess(output[:, 0].max().item(), 1e-10)
        torch.testing.assert_close(output[:, 1, 2, 2], raw[:, 1, 2, 2])
        alias = WanT2V._solve_flowtrack_control(
            raw, prev_control=raw * -3, flowtrack_lambda=0.2, flowtrack_memory_mode="none",
        )
        torch.testing.assert_close(alias, output)

    def test_zero_and_near_flat_support_bypass_otsu(self):
        with patch.object(WanT2V, "_otsu_response_threshold", side_effect=AssertionError):
            for amplitude in (0., 1e-13):
                raw = torch.full((3, 2, 5, 5), amplitude)
                support, _ = WanT2V._flowtrack_support(raw)
                torch.testing.assert_close(support, torch.ones_like(support))

    def test_channel_magnitude_and_spatial_pooling_share_a_video_threshold(self):
        raw = torch.zeros(2, 2, 5, 5)
        raw[:, 0, 2, 2] = torch.tensor([-3., 6.])
        with patch.object(WanT2V, "_otsu_response_threshold", return_value=torch.tensor(0.5)) as otsu:
            support, _ = WanT2V._flowtrack_support(raw, assignment_sharpness=10.)
        otsu.assert_called_once()
        expected = torch.zeros(1, 2, 5, 5)
        expected[:, 0, 1:4, 1:4] = 0.5
        torch.testing.assert_close(otsu.call_args.args[0], expected)
        self.assertAlmostEqual(support[0, 0, 2, 2].item(), 0.5)
        self.assertAlmostEqual(support[0, 1, 2, 2].item(), 4.5397869e-5)

    def test_otsu_separates_two_clusters(self):
        response = torch.tensor([0., 1., 1., 6., 7., 8.])
        threshold = WanT2V._otsu_response_threshold(response, bins=8)
        self.assertEqual(threshold.item(), 1.5)

    def test_half_precision_and_objective_equivalence(self):
        raw = torch.arange(100).reshape(2, 2, 5, 5).half()
        for lam in (0., 0.2):
            cost = WanT2V._compute_flowtrack_state_cost(raw, flowtrack_lambda=lam)
            self.assertTrue(torch.isfinite(cost).all())
            actual = WanT2V._solve_flowtrack_control(raw, flowtrack_lambda=lam)
            expected = raw.float() / (1. + lam + cost)
            torch.testing.assert_close(actual, expected.half())
            self.assertTrue((actual.abs() <= raw.abs()).all())


class ToyVelocity(torch.nn.Module):
    def __init__(self):
        super().__init__()
        self.calls = []

    def forward(self, latents, t, context, seq_len):
        self.calls.append((latents[0].clone(), t.item()))
        return [torch.ones_like(latents[0]) * context[0]]


class SamplingTests(unittest.TestCase):
    def setUp(self):
        pipe = WanT2V.__new__(WanT2V)
        pipe.device = torch.device("cpu")
        pipe.rank = 0
        pipe.sp_size = 1
        pipe.patch_size = (1, 2, 2)
        pipe.num_train_timesteps = 1000
        pipe.param_dtype = torch.bfloat16
        pipe.vae = SimpleNamespace(encode=list, decode=list)
        pipe.t5_cpu = True
        pipe.sample_neg_prompt = "null"
        values = {"source": 2., "target": 3., "null": 1.}
        pipe.text_encoder = lambda texts, device: [torch.tensor(values[texts[0]], device=device)]
        pipe.model = ToyVelocity()
        self.pipe = pipe
        self.video = torch.full((1, 2, 1, 4, 4), 0.5)

    def test_current_time_shared_noise_and_guided_difference(self):
        for name, cls in [("unipc", text2video.FlowUniPCMultistepScheduler),
                          ("dpm++", text2video.FlowDPMSolverMultistepScheduler)]:
            scheduler = cls(num_train_timesteps=1000, shift=1, use_dynamic_shifting=False)
            self.pipe.model.calls.clear()
            with self.subTest(solver=name), patch.object(text2video, cls.__name__, return_value=scheduler), \
                    patch.object(scheduler, "step", wraps=scheduler.step) as advance, \
                    patch.object(text2video, "tqdm", lambda x: x):
                output = self.pipe.edit(
                    self.video, "source", "target", sampling_steps=4, skip_timesteps=1,
                    seed=12, guide_scale=2., tgt_guide_scale=4., sample_solver=name,
                    flowtrack_state_mode="none", flowtrack_lambda=0.2, offload_model=False,
                )
                self.assertTrue(torch.isfinite(output).all())
                self.assertEqual(advance.call_count, 3)
                self.assertEqual(len(self.pipe.model.calls), 12)
                source = self.video[0]
                rng = torch.Generator().manual_seed(12)
                torch.randn(source.shape, generator=rng)  # skipped step
                for i, call in enumerate(advance.call_args_list, start=1):
                    u, time, state = call.args
                    q, label = self.pipe.model.calls[(i - 1) * 4]
                    p, _ = self.pipe.model.calls[(i - 1) * 4 + 1]
                    self.assertEqual(label, time.item())
                    noise = torch.randn(source.shape, generator=rng)
                    torch.testing.assert_close(q, torch.lerp(source, noise, scheduler.sigmas[i].float()))
                    torch.testing.assert_close(p - q, state[0] - source)
                    if i == 1:
                        torch.testing.assert_close(state[0], source)
                        # Guided velocities 9 and 3. With m0 = 0 the first input is 5.
                        torch.testing.assert_close(u, torch.full_like(u, 5.))

    def test_diagnostics_do_not_change_execution(self):
        options = dict(sampling_steps=4, skip_timesteps=1, seed=11, flowtrack_lambda=0.,
                       flowtrack_kappa=20., offload_model=False)
        with patch.object(text2video, "tqdm", lambda x: x):
            with self.assertLogs(level="INFO") as logs:
                logged = self.pipe.edit(self.video, "source", "target", flowtrack_log_stats=True, **options)
            plain = self.pipe.edit(self.video, "source", "target", **options)
            direct = self.pipe.edit(self.video, "source", "target", use_flowtrack=False, **options)
        torch.testing.assert_close(logged, plain)
        self.assertFalse(torch.allclose(plain, direct))
        self.assertEqual(sum("response_leakage=" in line for line in logs.output), 3)
