import base64, os, pathlib, shutil, subprocess, tempfile, time, unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]

class PhoneReview(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='ph-', dir=os.environ.get('TMPDIR'))
        self.addCleanup(self.tmp.cleanup)
        self.p = pathlib.Path(self.tmp.name)
        self.home = self.p/'home'; self.home.mkdir()
        # sc-spawner resets PATH, starting with the fixture's ~/.local/bin.
        if os.environ.get("WK_VERIFY_PS"):
            ps = self.home / ".local/bin/ps"
            ps.parent.mkdir(parents=True)
            ps.symlink_to(os.environ["WK_VERIFY_PS"])
        self.env = {k:v for k,v in os.environ.items() if not k.startswith(('WK_', 'SC_', 'CLAUDE_'))}
        self.env.update(HOME=str(self.home), USER='test', WK_SPAWN_BASE=str(self.p/'queue'), WK_SPAWN_CANCEL_GRACE_SEC='0', WK_SCRATCH_CLEANUP='0')

    def test_empty_options_rejected(self):
        for option in ('--add-dir', '--config-dir'):
            with self.subTest(option=option):
                r = subprocess.run([str(ROOT/'bin/sc-req'), 'example', '--agent', 'agy', option, '', str(self.p)], env=self.env, capture_output=True, text=True, timeout=4)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn(option, r.stderr)
                self.assertFalse((self.p/'queue/requests').exists())

    def test_installer_creates_log_directory_before_bootstrap(self):
        fake = self.p/'fake'; fake.mkdir()
        ctl = fake/'launchctl'; ctl.write_text('#!/bin/sh\n[ "$1" = bootstrap ] || exit 1\n[ -d "$HOME/.local/share/wk-spawn" ]\n'); ctl.chmod(0o755)
        env = dict(self.env, PATH=str(fake)+os.pathsep+self.env['PATH'])
        r = subprocess.run(['bash', str(ROOT/'install.sh'), '--load-agent'], env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((self.home/'.local/share/wk-spawn').is_dir())

    def test_spawn_auto_waits_for_slow_checkout(self):
        bindir = self.home/'.local/bin'; bindir.mkdir(parents=True, exist_ok=True)
        sc = bindir/'sc'
        sc.write_text('#!/bin/bash\nsleep 9\ntouch "$WK_SPAWN_CHECKOUT_DONE"\ntouch "$HOME/screen-started"\nsleep 2\n')
        sc.chmod(0o755)
        screen = self.p/'screen'
        screen.write_text('#!/bin/sh\n[ -f "$HOME/screen-started" ] && echo "123.wk-slow-1 (Detached)"\n')
        screen.chmod(0o755)
        ctl = self.p/'launchctl'
        ctl.write_text('#!/usr/bin/env python3\nimport os, plistlib, subprocess, sys\nif sys.argv[1] == "bootstrap":\n with open(sys.argv[3], "rb") as f: job = plistlib.load(f)\n subprocess.Popen(job["ProgramArguments"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)\n')
        ctl.chmod(0o755)
        env = dict(self.env, WK_SCREEN=str(screen), WK_LAUNCHCTL_BIN=str(ctl), WK_TMP_DIR=str(self.p/'tmp'))
        result = subprocess.run([str(ROOT/'bin/sc-spawn'), 'slow', '--auto', str(self.p)],
                                env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self.home/'screen-started').exists())

    def spawner(self, sc_text):
        bindir = self.p/'bin'; bindir.mkdir()
        for f in ('sc-spawner.sh','wk-common.sh'):
            shutil.copy2(ROOT/'bin'/f, bindir/f)
        sc = bindir/'sc'; sc.write_text('#!/bin/bash\n'+sc_text+'\n'); sc.chmod(0o755)
        fakebin = self.home/'.local/bin'; fakebin.mkdir(parents=True, exist_ok=True)
        screen = fakebin/'screen'; screen.write_text('#!/bin/sh\necho "123.wk-example (Detached)"\n'); screen.chmod(0o755)
        p = subprocess.Popen(['bash',str(bindir/'sc-spawner.sh')],env=self.env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (p.terminate(), p.wait(timeout=5)) if p.poll() is None else None)
        return p

    def request(self, args):
        req = self.p/'queue/requests'; req.mkdir(parents=True, exist_ok=True)
        payload = base64.b64encode(b''.join(x.encode()+b'\0' for x in args)).decode()
        result = self.p/'queue/results/test.result'
        result.unlink(missing_ok=True)
        (req/'test.req').write_text('example\t@argv-v1 '+payload+'\n')
        for _ in range(160):
            if result.exists(): return result.read_text()
            time.sleep(.05)
        self.fail('no spawner result')

    def test_claude_exact_retry_and_agy_not_shortcut(self):
        self.spawner('echo called >> "$HOME/calls"; exit 1')
        r = self.request(['--exact-name','--agent','claude',str(self.p)])
        self.assertIn('OK already-running',r)
        self.assertFalse((self.home/'calls').exists())
        self.assertIn('OK already-running', self.request(['--exact-name',str(self.p)]))
        r = self.request(['--exact-name','--agent','agy',str(self.p)])
        self.assertTrue(r.startswith('FAIL'))
        self.assertTrue((self.home/'calls').exists())

    def test_auto_request_rejects_already_running_and_unverified_generation(self):
        screen = self.p/'screen'
        screen.write_text('#!/bin/sh\nexit 1\n'); screen.chmod(0o755)
        self.env['WK_SCREEN'] = str(screen)
        for response in ('OK already-running', 'OK spawned generation=other sid=other'):
            with self.subTest(response=response):
                p = subprocess.Popen([str(ROOT/'bin/sc-req'), 'example', '--exact-name', '--auto', str(self.p)],
                                     env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                req = self.p/'queue/requests'
                try:
                    for _ in range(200):
                        pending = list(req.glob('*.req')) if req.exists() else []
                        if pending: break
                        time.sleep(.05)
                    self.assertTrue(pending)
                    result = self.p/'queue/results'/pending[0].with_suffix('.result').name
                    result.parent.mkdir(parents=True, exist_ok=True)
                    result.write_text(response+'\n')
                    out, err = p.communicate(timeout=8)
                    self.assertNotEqual(p.returncode, 0, out+err)
                    self.assertIn('auto', err)
                finally:
                    if p.poll() is None:
                        p.kill(); p.communicate()
                    for old in req.glob('*.req'): old.unlink()

    def test_custom_queue_uses_real_sid_and_rejects_missing(self):
        common = ROOT/'bin/wk-common.sh'
        sc = f'. "{common}"\nif [ "$CREATE_BINDING" = 1 ]; then d="$HOME/.local/share/wk-spawn/sid"; mkdir -p "$d"; wk_sid_binding_create "$d" example gen1 sid1 "$HOME" "" launch1; wk_sid_publish_atomic "$d" example sid1 "$HOME" "" launch1 gen1; fi\nexit 0'
        self.env['CREATE_BINDING']='1'; self.spawner(sc)
        r = self.request(['--agent','agy',str(self.p)])
        self.assertIn('OK spawned generation=gen1 sid=sid1',r)
        shutil.rmtree(self.home/'.local/share/wk-spawn/sid')
        # A successful CLI with no binding must not be accepted.
        (self.p/'bin/sc').write_text('#!/bin/bash\nexit 0\n')
        r = self.request(['--agent','agy',str(self.p)])
        self.assertTrue(r.startswith('FAIL'),r)

    def test_worker_dispatched_once_while_running(self):
        fake=self.p/'fake'; fake.write_text('#!/bin/sh\nsleep 4\nprintf \'{"result":"ok"}\\n\'\n'); fake.chmod(0o755)
        self.env.update(WK_CLAUDE_BIN=str(fake),SC_MAX_ACTIVE='0',SC_MAX_ACTIVE_GLOBAL='0')
        sp=subprocess.Popen(['bash',str(ROOT/'bin/sc-spawner.sh')],env=self.env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            r=subprocess.run([str(ROOT/'bin/sc'),'run','claude','--detach','-'], input='hello',text=True,capture_output=True,env=self.env,timeout=10)
            self.assertEqual(r.returncode,0,r.stderr)
            import json
            rid=json.loads(r.stdout)['id']
            time.sleep(3.5)
            log=(self.p/'queue/spawner.log').read_text()
            self.assertEqual(log.count('id='+rid+' run worker started'),1)
            self.assertEqual(log.count('id='+rid+' claimed'),1,log)
            subprocess.run([str(ROOT/'bin/sc'),'result',rid,'--wait','8'],env=self.env,capture_output=True,timeout=12)
        finally:
            sp.terminate(); sp.wait(timeout=5)

    def test_removed_notification_setting_stops_without_spawner_restart(self):
        import json
        bindir=self.p/'bin'; shutil.copytree(ROOT/'bin',bindir)
        (bindir/'wk-notify-event.sh').write_text('printf "%s\\n" "${WK_NOTIFY_EVENTS:-unset}" >> "$HOME/notified"\n')
        conf=self.home/'.config/sc/sc.conf'; conf.parent.mkdir(parents=True)
        self.env.update(WK_CLAUDE_BIN='/usr/bin/true',SC_MAX_ACTIVE='0',SC_MAX_ACTIVE_GLOBAL='0')
        for inherited, expected in ((None, ['1', 'unset']), ('0', ['1', '0'])):
            with self.subTest(inherited=inherited):
                (self.home/'notified').unlink(missing_ok=True)
                conf.write_text('WK_NOTIFY_EVENTS=1\n')
                env=dict(self.env)
                if inherited is not None: env['WK_NOTIFY_EVENTS']=inherited
                sp=subprocess.Popen(['bash',str(bindir/'sc-spawner.sh')],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                try:
                    for count, value in enumerate(expected, 1):
                        r=subprocess.run([str(bindir/'sc'),'run','claude','--detach','-'],input='hello',text=True,capture_output=True,env=self.env,timeout=10)
                        self.assertEqual(r.returncode,0,r.stderr)
                        subprocess.run([str(bindir/'sc'),'result',json.loads(r.stdout)['id'],'--wait','10'],env=self.env,capture_output=True,timeout=15)
                        for _ in range(100):
                            if (self.home/'notified').exists() and len((self.home/'notified').read_text().splitlines())>=count: break
                            time.sleep(.05)
                        self.assertEqual((self.home/'notified').read_text().splitlines(),expected[:count])
                        conf.write_text('')
                finally:
                    sp.terminate(); sp.wait(timeout=5)

    def test_cancelled_auto_checkout_releases_the_spawner(self):
        repo=self.p/'repo'; repo.mkdir()
        for args in (('init','-q'),('config','user.name','T'),('config','user.email','t@example.invalid'),('commit','--allow-empty','-qm','initial')):
            subprocess.run(['git','-C',str(repo),*args],check=True,capture_output=True)
        hook=repo/'.git/hooks/post-checkout'; hook.write_text('#!/bin/sh\ntouch "$HOME/hook-started"\nsleep 60\n'); hook.chmod(0o755)
        fakebin=self.home/'.local/bin'; fakebin.mkdir(parents=True,exist_ok=True)
        screen=fakebin/'screen'; screen.write_text('#!/bin/sh\nexit 1\n'); screen.chmod(0o755)
        env=dict(self.env,WK_SCREEN=str(screen),WK_AGY_BIN='/usr/bin/true',WK_TMP_DIR=str(self.p/'tmp'),WK_LAUNCH_DIAG='0')
        req=self.p/'queue/requests'; req.mkdir(parents=True)
        def put(name,args):
            payload=base64.b64encode(b''.join(x.encode()+b'\0' for x in args)).decode()
            (req/(name+'.tmp')).write_text(name+'\t@argv-v1 '+payload+'\n')
            (req/(name+'.tmp')).rename(req/(name+'.req'))
        def wait(path,limit):
            end=time.monotonic()+limit
            while not path.exists() and time.monotonic()<end: time.sleep(.05)
            self.assertTrue(path.exists(),path)
        sp=subprocess.Popen(['bash',str(ROOT/'bin/sc-spawner.sh')],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            put('first',['--exact-name','--agent','agy','--auto',str(repo)])
            wait(self.home/'hook-started',20)
            (req/'first.cancel').touch()
            put('second',['--exact-name','--agent','agy',str(self.p/'missing')])
            wait(self.p/'queue/results/second.result',20)
            self.assertIn('request cancelled',(self.p/'queue/results/first.result').read_text())
            self.assertEqual(list(self.p.glob('repo-wk-auto-*')),[])
        finally:
            sp.terminate(); sp.wait(timeout=5)
            subprocess.run(['pkill','-f',str(hook)],capture_output=True)

    def test_worker_recovers_after_spawner_restart(self):
        import json
        fake=self.p/'fake'; fake.write_text('#!/bin/sh\necho start >> "$HOME/worker-calls"\nsleep 3\ncat "$FAKE_OUTPUT"\n'); fake.chmod(0o755)
        self.env.update(WK_CLAUDE_BIN=str(fake),FAKE_OUTPUT=str(ROOT/'tests/fixtures/run/claude-success.json'),SC_MAX_ACTIVE='0',SC_MAX_ACTIVE_GLOBAL='0')
        def start():
            return subprocess.Popen(['bash',str(ROOT/'bin/sc-spawner.sh')],env=self.env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        sp=start()
        try:
            r=subprocess.run([str(ROOT/'bin/sc'),'run','claude','--detach','-'],input='hello',text=True,capture_output=True,env=self.env,timeout=10)
            self.assertEqual(r.returncode,0,r.stderr)
            rid=json.loads(r.stdout)['id']
            calls=self.home/'worker-calls'
            for _ in range(100):
                if calls.exists(): break
                time.sleep(.05)
            self.assertTrue(calls.exists())
            sp.terminate(); sp.wait(timeout=5)
            sp=start()
            result=subprocess.run([str(ROOT/'bin/sc'),'result',rid,'--wait','10'],env=self.env,capture_output=True,text=True,timeout=15)
            self.assertEqual(json.loads(result.stdout)[0]['status'],'ok',result.stdout+result.stderr)
            self.assertEqual(calls.read_text().splitlines(),['start'])
        finally:
            if sp.poll() is None:
                sp.terminate(); sp.wait(timeout=5)

    def test_readmes_link_to_node_runtime_in_guides(self):
        for suffix, heading in (
            ('.md', 'CLI paths for background jobs'),
            ('.ja.md', 'バックグラウンド実行時の CLI 設定'),
        ):
            with self.subTest(suffix=suffix):
                guide_path = f'docs/guide{suffix}'
                anchor = heading.lower().replace(' ', '-')
                readme = (ROOT / f'README{suffix}').read_text()
                self.assertIn(f']({guide_path}#{anchor})', readme)
                guide = (ROOT / guide_path).read_text()
                self.assertIn(f'#### {heading}\n', guide)
                self.assertIn('/absolute/path/to/node', guide)
                self.assertIn('WK_GEMINI_BIN', guide)

if __name__ == '__main__': unittest.main()
