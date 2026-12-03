"""Local component assets and provenance, no student DB or school requests."""
import json
from pathlib import Path
import re
import unittest
from fastapi.testclient import TestClient
from backend.app.main import app

ROOT=Path(__file__).resolve().parents[1]
WEB=ROOT/'frontend/journey'


class UiThemeTests(unittest.TestCase):
    def test_root_and_login_are_the_same_login_entry_without_a_landing_screen(self):
        source=(WEB/'journey.js').read_text(encoding='utf-8')
        self.assertNotIn('renderHome',source)
        self.assertNotIn('class="hero"',source)
        self.assertNotIn('시작하기',source)
        with TestClient(app) as client:
            root=client.get('/')
            for url in ('/login.html','/index.html'):
                self.assertEqual(root.content,client.get(url).content)
            self.assertEqual(root.status_code,200)
            self.assertIn('<body data-page="login">',root.text)
            self.assertIn('<title>로그인 · SSU-Time</title>',root.text)
        self.assertNotIn('.hero',(WEB/'base.css').read_text(encoding='utf-8'))

    def test_login_keeps_credentials_controls_without_welcome_slogans(self):
        source=(WEB/'journey.js').read_text(encoding='utf-8')
        login=source.split('async function renderLogin() {',1)[1].split('session = await request',1)[0]
        self.assertNotIn('나에게 맞는 수업을 찾는 첫걸음',login)
        self.assertNotIn('WELCOME TO YOUR SEMESTER',login)
        for required in ('유세인트 로그인', 'for="student-id"', 'for="school-password"',
                         'id="school-login"', 'type="password"', 'autocomplete="current-password"',
                         'id="school-submit"', 'id="demo-login"', 'id="continue-session"'):
            self.assertIn(required,login)
        self.assertNotIn('<footer',(WEB/'login.html').read_text(encoding='utf-8'))

    def test_all_pages_load_same_local_theme_and_preserve_native_dialog(self):
        with TestClient(app) as client:
            for name in ('index','login','courses','basics','needs','general','results'):
                html=client.get('/' if name=='index' else f'/{name}.html')
                self.assertEqual(html.status_code,200)
                self.assertIn('journey.css?v=school-record-20261203',html.text)
                self.assertIn('journey.js?v=elective-evidence-20261203',html.text)
                self.assertIn('<dialog id="detail-dialog"',html.text)
                self.assertIn('class="error alert alert-danger"',html.text)
                self.assertNotRegex(html.text,r'(?:src|href)="https?://')

    def test_selective_css_imports_are_served_in_branding_order(self):
        with TestClient(app) as client:
            response=client.get('/journey.css')
            imports=re.findall(r'@import url\("([^\"]+)"\)',response.text)
            self.assertEqual([p.split('?')[0] for p in imports],
                ['/vendor/ssu-minty.min.css','/base.css','/ui-theme.css'])
            for url in imports:
                css=client.get(url)
                self.assertEqual(css.status_code,200,url)
                self.assertIn('text/css',css.headers['content-type'])

    def test_compiled_css_contains_real_components_without_network_fonts_or_reboot(self):
        css=(WEB/'vendor/ssu-minty.min.css').read_text(encoding='utf-8')
        self.assertIn('Bootstrap 5.3.8',css);self.assertIn('Bootswatch Minty 5.3.8',css)
        for selector in ('.btn-check','.form-control','.form-select','.form-check-input','.row','.col-md-4','.badge','.alert'):
            self.assertIn(selector,css)
        self.assertNotRegex(css,r'@import|url\([\s\"\x27]*https?://')
        self.assertNotIn('.progress{',css);self.assertNotIn('.modal{',css)
        self.assertLess(len(css.encode()),100_000)

    def test_versions_and_license_notices_are_preserved(self):
        deps=json.loads((ROOT/'package.json').read_text())['devDependencies']
        lock=json.loads((ROOT/'package-lock.json').read_text())['packages']
        for name in ('bootstrap','bootswatch'):
            self.assertEqual(deps[name],'5.3.8')
            self.assertEqual(lock['node_modules/'+name]['version'],'5.3.8')
            license=(WEB/'vendor'/f'{name}-LICENSE.txt').read_text()
            self.assertIn('Permission is hereby granted',license)
            self.assertIn('THE SOFTWARE IS PROVIDED',license)

    def test_customization_does_not_replace_native_dialog_or_fetch_private_inputs(self):
        source=(ROOT/'frontend/theme/ssu-minty.scss').read_text()
        self.assertIn('$web-font-path: false',source)
        self.assertIn('$min-contrast-ratio: 4.5',source)
        self.assertIn('bootswatch/dist/minty/bootswatch',source)
        helper=(WEB/'ui-components.js').read_text()
        for operation in ('fetch(','.innerHTML','.value =','.checked =','.disabled =','addEventListener('):
            self.assertNotIn(operation,helper)


if __name__=='__main__':unittest.main()
