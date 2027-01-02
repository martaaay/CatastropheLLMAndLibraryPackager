import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core import card, hardware, model_plan, setup, share


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for target in (patch.object(model_plan, 'PLAN_FILE', str(self.root / 'model-plan.json')),
                       patch.object(hardware, 'MODELS_FILE', str(self.root / 'models.json')),
                       patch.object(hardware, 'apply_opencode'),
                       patch.object(hardware, 'component_choices', return_value={'coding': True})):
            target.start()
            self.addCleanup(target.stop)


class Options(Base):
    def test_everything_offered_fits_except_the_smallest_fallback(self):
        ids = [cid for cid, _ in model_plan.PRESETS] + ['nvidia-6', 'mac-36', 'cpu-64']
        for cid in ids:
            hw = model_plan.computer(cid)
            for role in model_plan.ROLES:
                offered = model_plan.options(hw, role)
                self.assertTrue(offered[0]['recommended'])
                self.assertEqual(offered[0]['name'], hardware.plan(hw)['roles'][role][0])
                self.assertEqual(len(offered), len({o['name'] for o in offered}))
                for o in offered[1:]:
                    self.assertTrue(model_plan.fits(o['name'], hw), (cid, o))
                if hardware.usable_gb(hw) >= 7:
                    self.assertTrue(model_plan.fits(offered[0]['name'], hw), (cid, offered[0]))

    def test_every_default_is_in_the_catalog(self):
        for _, _, roles in hardware.TIERS:
            for role, tags in roles.items():
                self.assertIn(role, hardware.CATALOG[tags[0]][1])

    def test_rejects_unknown_computers_and_models(self):
        for cid in ('', 'nvidia-0', 'nvidia-3', 'mac-900', 'amd-16', '../x', None):
            with self.assertRaises(model_plan.PlanError):
                model_plan.computer(cid)
        for pick in ({'main': 'qwen4:35b-a3b'}, {'main': '--help'}, {'other': 'x'}, []):
            with self.assertRaises(model_plan.PlanError):
                model_plan.check_pick(model_plan.computer('nvidia-8'), pick)


class Drive(Base):
    def test_default_drive_is_unchanged(self):
        self.assertEqual(set(card.card_model_names()), {
            'qwen3:30b', 'qwen3-coder:30b', 'qwen3:8b', 'qwen2.5-coder:7b', 'qwen2.5-coder:1.5b', 'nomic-embed-text'})

    def test_union_has_no_duplicates(self):
        model_plan.save({'nvidia-16': {}, 'mac-24': {}, 'nvidia-12': {'main': 'gemma4:12b'}})
        names = card.card_model_names()
        self.assertEqual(len(names), len(set(names)))
        self.assertIn('gemma4:12b', names)
        self.assertNotIn('qwen3:30b', names)

    def test_bad_plan_file_falls_back(self):
        for text in ('', '[]', '{"computers": []}', '{"computers": {"x": {}, "nvidia-8": {"main": "nope"}}}'):
            Path(model_plan.PLAN_FILE).write_text(text)
            self.assertEqual(model_plan.load(), {})

    def test_plan_travels_on_a_drive_but_not_in_a_share(self):
        src, dst = self.root / 'src', self.root / 'dst'
        src.mkdir()
        for name in ('model-plan.json', 'models.json', 'start.sh'):
            (src / name).write_text('x')
        with contextlib.redirect_stdout(io.StringIO()):
            card.copy_localllm(str(dst), (), src_root=str(src))
        self.assertEqual({p.name for p in (dst / 'LocalLLM').iterdir()}, {'model-plan.json', 'start.sh'})
        self.assertTrue(share._skip('model-plan.json'))


class AutoChoose(Base):
    def choose(self, cid, installed):
        body = json.dumps({'models': [{'name': n if ':' in n else n + ':latest'} for n in installed]}).encode()
        with patch.object(hardware, 'detect', return_value=model_plan.computer(cid)), \
                patch('core.util.http_ok', return_value=True), \
                patch('urllib.request.urlopen', return_value=contextlib.closing(io.BytesIO(body))):
            return hardware.auto_choose()

    def test_moving_a_drive_between_computers(self):
        model_plan.save({'nvidia-24': {}, 'nvidia-12': {'main': 'gemma4:12b'}})
        installed = card.card_model_names()
        self.assertEqual(self.choose('nvidia-24', installed)['main'], 'qwen3:30b')
        # The 24 GB model is still installed, but this card can't hold it.
        self.assertEqual(self.choose('nvidia-12', installed)['main'], 'gemma4:12b')
        self.assertEqual(self.choose('nvidia-24', installed)['main'], 'qwen3:30b')

    def test_choice_is_remembered_per_computer(self):
        big = hardware.plan(model_plan.computer('nvidia-24'))
        mine = {'main': 'gpt-oss:20b', 'coder': 'gpt-oss:20b', 'autocomplete': 'qwen2.5-coder:1.5b', 'embed': 'nomic-embed-text'}
        hardware.save(mine, big, picked=True)
        installed = [*card.card_model_names(), 'gpt-oss:20b']
        self.choose('nvidia-8', installed)
        self.assertEqual(self.choose('nvidia-24', installed), mine)
        self.assertEqual(hardware.picked_models(big['hw']), mine)

    def test_keeps_working_models_when_nothing_fits_better(self):
        hardware.save({'main': 'custom:1'}, hardware.plan(model_plan.computer('nvidia-24')))
        self.assertEqual(self.choose('nvidia-8', ['custom:1']), {'main': 'custom:1'})


class Get(Base):
    def run_get(self, pulls, up=True, **kwargs):
        self.pulled = []

        def run(cmd):
            self.pulled.append(cmd[-1])
            return pulls(cmd[-1])
        with patch.object(hardware, 'detect', return_value=model_plan.computer('nvidia-24')), \
                patch.object(model_plan, 'run', side_effect=run), \
                patch.object(model_plan.ollama, 'external_model', return_value=None), \
                patch('core.services.ollama_up', return_value=up), patch('core.services.chat_up', return_value=False), \
                contextlib.redirect_stdout(io.StringIO()):
            return model_plan.get(**kwargs)

    def test_downloads_once_and_saves_the_pick(self):
        model_plan.save({'nvidia-24': {'main': 'qwen3.8:27b'}, 'nvidia-8': {}})
        self.assertEqual(self.run_get(lambda t: 0, pick={'main': 'qwen3.8:27b'}), 0)
        self.assertEqual(len(self.pulled), len(set(self.pulled)))
        self.assertIn('qwen3:8b', self.pulled)
        self.assertEqual(hardware.chosen()['main'], 'qwen3.8:27b')

    def test_failed_download_keeps_the_old_choice(self):
        hardware.save({'main': 'old'}, hardware.plan(model_plan.computer('nvidia-24')))
        self.assertEqual(self.run_get(lambda t: 1), 1)
        self.assertEqual(hardware.chosen(), {'main': 'old'})

    def test_drive_only_leaves_this_computer_alone(self):
        model_plan.save({'nvidia-8': {}})
        self.assertEqual(self.run_get(lambda t: 0, this=False), 0)
        self.assertFalse(Path(hardware.MODELS_FILE).exists())

    def test_choice_before_setup_is_what_setup_installs(self):
        self.assertEqual(self.run_get(lambda t: 0, up=False, pick={'main': 'gemma4:26b'}), 0)
        self.assertEqual(self.pulled, [])
        pulled = []
        with patch.object(hardware, 'detect', return_value=model_plan.computer('nvidia-24')), \
                patch.object(setup, 'run', side_effect=lambda cmd: pulled.append(cmd[-1]) or 0), \
                patch.object(setup.ollama, 'external_model', return_value=None), contextlib.redirect_stdout(io.StringIO()):
            setup.pull_models()
        self.assertIn('gemma4:26b', pulled)
        self.assertNotIn('qwen3:30b', pulled)
        self.assertEqual(hardware.chosen()['main'], 'gemma4:26b')


if __name__ == '__main__':
    unittest.main()
