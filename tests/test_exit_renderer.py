"""Compile the production renderer gate and reject inline virtual definitions."""
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

from test_exit import exit_patch

CONTENT = Path('content/public/browser/content_browser_client')
CHROME = Path('chrome/browser/chrome_content_browser_client')
METHOD = 'IsRendererProcessLaunchAllowed'


def definition(text, owner):
    matches = re.findall(r'bool ' + owner + '::' + METHOD + r'\(\)\s*\{[^{}]*\}', text)
    if len(matches) != 1:
        raise ValueError(f'Expected one out-of-line {owner} renderer gate')
    return matches[0]


def verify_renderer_gate(src):
    content_h, content_cc = [(src / CONTENT.with_suffix(suffix)).read_text()
                             for suffix in ('.h', '.cc')]
    chrome_h, chrome_cc = [(src / CHROME.with_suffix(suffix)).read_text()
                           for suffix in ('.h', '.cc')]
    base_decl = f'virtual bool {METHOD}();'
    chrome_decl = f'bool {METHOD}() override;'
    for text, declaration in ((content_h, base_decl), (chrome_h, chrome_decl)):
        # Chromium's clang plugin rejects even a trivial non-empty virtual body
        # in the class declaration. Both the base and override must stay out of line.
        if text.count(METHOD) != 1 or declaration not in text:
            raise ValueError('Renderer gate must have a declaration-only header')
    chrome_guard = '#if BUILDFLAG(IS_ANDROID)\n  ' + chrome_decl + '\n#endif'
    if chrome_guard not in chrome_h:
        raise ValueError('Chrome renderer gate must be Android-only')
    if 'chrome/browser/android/argon_exit.h' in chrome_h:
        raise ValueError('Keep the Android exit implementation out of the public header')
    base_body = definition(content_cc, 'ContentBrowserClient')
    chrome_body = definition(chrome_cc, 'ChromeContentBrowserClient')
    chrome_body = '#if BUILDFLAG(IS_ANDROID)\n' + chrome_body + '\n#endif'
    if chrome_body not in chrome_cc:
        raise ValueError('Chrome renderer gate definition must be Android-only')

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / 'gate.h').write_text('''#pragma once
#define BUILDFLAG(flag) (flag)
namespace content {
class ContentBrowserClient {
 public:
  virtual ~ContentBrowserClient() = default;
  ''' + base_decl + '''
};
}
class ChromeContentBrowserClient : public content::ContentBrowserClient {
 public:
''' + chrome_guard + '''
};
namespace argon { bool IsExitInProgress(); }
''')
        (root / 'gate.cc').write_text('#include "gate.h"\nnamespace content {\n'
                                     + base_body + '\n}\n' + chrome_body + '\n')
        (root / 'main.cc').write_text('''#include "gate.h"
#include <cassert>
bool exiting = false;
namespace argon { bool IsExitInProgress() { return exiting; } }
int main() {
  content::ContentBrowserClient other_embedder;
  ChromeContentBrowserClient chrome;
  content::ContentBrowserClient* client = &chrome;
  assert(other_embedder.IsRendererProcessLaunchAllowed());
  assert(client->IsRendererProcessLaunchAllowed());
  exiting = true;
  assert(other_embedder.IsRendererProcessLaunchAllowed());
  assert(client->IsRendererProcessLaunchAllowed() == !BUILDFLAG(IS_ANDROID));
  exiting = false;
  assert(client->IsRendererProcessLaunchAllowed());
}
''')
        for android in (0, 1):
            binary = root / f'gate-{android}'
            subprocess.run(['g++', '-std=c++20', '-Wall', '-Wextra', '-Werror',
                            f'-DIS_ANDROID={android}', str(root / 'gate.cc'),
                            str(root / 'main.cc'), '-o', str(binary)],
                           check=True, capture_output=True, text=True)
            subprocess.run([str(binary)], check=True, capture_output=True, text=True)
    return 'PASS: out-of-line renderer gate, Android shutdown and other embedders'



BARRIER_ADAPTER = r"""
#include <algorithm>
#include <cassert>
#include <deque>
#include <functional>
#include <memory>
#include <type_traits>
#include <set>
#include <utility>
#include <vector>
#define FROM_HERE 0
namespace base {
using OnceClosure = std::function<void()>;
template<class Signature> using OnceCallback = std::function<Signature>;
inline OnceClosure BindOnce(OnceCallback<void(bool)> done, bool success) {
  return [done = std::move(done), success] { done(success); };
}
template<class T> struct WeakPtr {
  T* pointer;
  std::weak_ptr<int> life;
  T* get() const { return life.expired() ? nullptr : pointer; }
};
template<class T> class WeakPtrFactory {
 public:
  explicit WeakPtrFactory(T* owner) : owner_(owner) {}
  WeakPtr<T> GetWeakPtr() { return {owner_, life_}; }
 private:
  T* owner_;
  std::shared_ptr<int> life_ = std::make_shared<int>(0);
};
template<class T, class A>
OnceClosure BindOnce(void (T::*method)(A), WeakPtr<T> weak, A arg) {
  static_assert(!std::is_pointer_v<A>, "Do not queue host addresses");
  return [=] { if (auto* object = weak.get()) (object->*method)(arg); };
}
class SequencedTaskRunner {
 public:
  static SequencedTaskRunner* GetCurrentDefault() {
    static SequencedTaskRunner runner;
    return &runner;
  }
  void PostTask(int, OnceClosure task) { tasks.push_back(std::move(task)); }
  void Drain() {
    while (!tasks.empty()) {
      auto task = std::move(tasks.front());
      tasks.pop_front();
      task();
    }
  }
  std::deque<OnceClosure> tasks;
};
}
namespace content {
enum class ChildProcessId : int {};
class RenderProcessHost;
struct ChildProcessTerminationInfo {};
class RenderProcessHostObserver {
 public:
  virtual ~RenderProcessHostObserver() = default;
  virtual void RenderProcessReady(RenderProcessHost*) {}
  virtual void RenderProcessExited(RenderProcessHost*, const ChildProcessTerminationInfo&) {}
  virtual void RenderProcessHostDestroyed(RenderProcessHost*) {}
};
class RenderProcessHost {
 public:
  static inline std::vector<RenderProcessHost*> hosts;
  static inline bool notifying = false;
  static inline int next_id = 0;
  ChildProcessId GetID() const { return id_; }
  static RenderProcessHost* FromID(ChildProcessId id) {
    for (auto* host : hosts) {
      if (host->GetID() == id) return host;
    }
    return nullptr;
  }
  struct Iterator {
    size_t index = 0;
    bool IsAtEnd() const { return index == hosts.size(); }
    void Advance() { ++index; }
    RenderProcessHost* GetCurrentValue() const { return hosts[index]; }
  };
  static Iterator AllHostsIterator() { return {}; }
  bool IsInitializedAndNotDead() const { return alive; }
  bool IsReady() const { return ready; }
  void AddObserver(RenderProcessHostObserver* observer) { observers.push_back(observer); }
  void RemoveObserver(RenderProcessHostObserver* observer) { std::erase(observers, observer); }
  template<class Callback> void Notify(Callback callback) {
    // Model Chromium's non-reentrant ObserverList policy.
    assert(!notifying);
    notifying = true;
    auto copy = observers;
    for (auto* observer : copy) callback(observer);
    notifying = false;
  }
  void Ready() {
    ready = true;
    Notify([&](auto* observer) { observer->RenderProcessReady(this); });
  }
  bool Shutdown(int) {
    assert(!notifying);
    assert(alive && ready);
    ++shutdowns;
    if (refuse_shutdown) return false;
    alive = false;
    Notify([&](auto* observer) { observer->RenderProcessExited(this, {}); });
    return true;
  }
  void Destroy() {
    alive = false;
    Notify([&](auto* observer) { observer->RenderProcessHostDestroyed(this); });
    std::erase(hosts, this);
  }
  bool alive = true;
  bool ready = false;
  bool refuse_shutdown = false;
  int shutdowns = 0;
  std::vector<RenderProcessHostObserver*> observers;
 private:
  const ChildProcessId id_ = static_cast<ChildProcessId>(++next_id);
};
}
"""

BARRIER_SCENARIOS = r"""
int main() {
  using content::RenderProcessHost;
  auto* tasks = base::SequencedTaskRunner::GetCurrentDefault();
  int completions = 0;
  auto complete = [&](bool success) {
    assert(!RenderProcessHost::notifying);
    assert(success);
    ++completions;
  };
  {
    RenderProcessHost ready, delayed;
    ready.ready = true;
    RenderProcessHost::hosts = {&ready, &delayed};
    (new RendererBarrier(complete, true))->Start();
    assert(ready.shutdowns == 1 && completions == 0);
    delayed.Ready();
    assert(delayed.shutdowns == 0 && completions == 0);
    tasks->Drain();
    assert(delayed.shutdowns == 1 && completions == 1);
    assert(ready.observers.empty() && delayed.observers.empty());
  }
  {
    RenderProcessHost delayed;
    RenderProcessHost::hosts = {&delayed};
    (new RendererBarrier(complete, true))->Start();
    delayed.Ready();
    // Destruction before the posted shutdown must invalidate the callback.
    delayed.Destroy();
    assert(completions == 1 && delayed.shutdowns == 0);
    tasks->Drain();
    assert(completions == 2 && delayed.shutdowns == 0);
  }
  {
    auto destroyed = std::make_unique<RenderProcessHost>();
    RenderProcessHost survivor;
    RenderProcessHost::hosts = {destroyed.get(), &survivor};
    (new RendererBarrier(complete, true))->Start();
    destroyed->Ready();
    auto id = destroyed->GetID();
    destroyed->Destroy();
    destroyed.reset();  // Actually free the host while the barrier is alive.
    assert(RenderProcessHost::FromID(id) == nullptr);
    tasks->Drain();
    assert(completions == 2 && survivor.shutdowns == 0);
    survivor.Ready();
    tasks->Drain();
    assert(completions == 3 && survivor.shutdowns == 1);
  }
  {
    RenderProcessHost refused, survivor;
    refused.ready = true;
    survivor.ready = true;
    refused.refuse_shutdown = true;
    RenderProcessHost::hosts = {&refused, &survivor};
    int failures = 0;
    (new RendererBarrier([&](bool success) {
      assert(!success && !RenderProcessHost::notifying);
      ++failures;
    }, true))->Start();
    assert(failures == 0 && refused.alive);
    tasks->Drain();
    assert(failures == 1 && refused.observers.empty() && survivor.observers.empty());
    assert(survivor.ready && survivor.alive && survivor.shutdowns == 0);
    tasks->Drain();
    assert(failures == 1);
  }
  {
    RenderProcessHost refused, survivor;
    refused.refuse_shutdown = true;
    RenderProcessHost::hosts = {&refused, &survivor};
    int failures = 0;
    (new RendererBarrier([&](bool success) {
      assert(!success && !RenderProcessHost::notifying);
      ++failures;
    }, true))->Start();
    refused.Ready();
    tasks->Drain();
    assert(failures == 1 && refused.alive && survivor.observers.empty());
  }
  {
    RenderProcessHost ready;
    ready.ready = true;
    RenderProcessHost::hosts = {&ready};
    int failures = 0;
    FailureCall([&](bool success) {
      assert(!success && !RenderProcessHost::notifying);
      ++failures;
    });
    assert(ready.shutdowns == 1 && failures == 0);
    tasks->Drain();
    assert(failures == 1 && ready.observers.empty());
  }
  RenderProcessHost::hosts.clear();
  ModelCall(complete, true);
  assert(completions == 3);
  tasks->Drain();
  assert(completions == 4);
}
"""


class ExitRendererTests(unittest.TestCase):
    def source_tree(self, root):
        sources = {
            CONTENT.with_suffix('.h'): '  virtual ~ContentBrowserClient() = default;',
            CONTENT.with_suffix('.cc'): 'namespace content {\n}\n',
            CHROME.with_suffix('.h'): '  ~ChromeContentBrowserClient() override;',
            CHROME.with_suffix('.cc'): '#include "build/build_config.h"\n'
                'ChromeContentBrowserClient::ChromeContentBrowserClient() {}\n',
        }
        for path, value in sources.items():
            transform = exit_patch.TRANSFORMS[path]
            value = transform(value)
            self.assertEqual(transform(value), value)
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(value)

    @unittest.skipUnless(shutil.which('g++'), 'C++ compiler required')
    def test_out_of_line_definitions_link_and_preserve_renderer_policy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.source_tree(root)
            self.assertIn('PASS:', verify_renderer_gate(root))

    @unittest.skipUnless(shutil.which('g++'), 'C++ compiler required')
    def test_renderer_barrier_never_reenters_observer_notifications(self):
        native = (Path(__file__).resolve().parents[1] /
                  'chromium_overlay/chrome/browser/android/argon_exit.cc').read_text()
        start = native.index('class RendererBarrier :')
        end = native.index('\nvoid PrepareModels(', start)
        # A single typed factory must cover both preparation paths. Compile the
        # actual calls extracted from each function rather than duplicate them.
        self.assertEqual(native.count('new RendererBarrier('), 1)
        models = native[end:native.index('\nuint64_t RemovalMask(', end)]
        jni_start = native.index('static void JNI_ArgonExitBridge_Prepare(')
        jni_end = native.index('static void JNI_ArgonExitBridge_Clear(', jni_start)
        jni = native[jni_start:jni_end]
        model_call = next(line.strip() for line in models.splitlines()
                          if line.strip().startswith('StopRenderers('))
        failure_call = next(line.strip() for line in jni.splitlines()
                            if line.strip().startswith('StopRenderers('))
        self.assertIn('if (!success->data)', jni)
        self.assertEqual(failure_call, 'StopRenderers(std::move(finished), false);')
        self.assertIn('PrepareModels(close_tabs, recovery, std::move(finished));', jni)
        call_sites = ('void ModelCall(base::OnceCallback<void(bool)> done, bool prepared) { '
                      + model_call + ' }\n'
                      + 'void FailureCall(base::OnceCallback<void(bool)> finished) { '
                      + failure_call + ' }\n')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, binary = root / 'barrier.cc', root / 'barrier'
            source.write_text(BARRIER_ADAPTER + native[start:end] + call_sites + BARRIER_SCENARIOS)
            subprocess.run(['g++', '-std=c++20', '-Wall', '-Wextra', '-Werror',
                            str(source), '-o', str(binary)], check=True, capture_output=True, text=True)
            subprocess.run([str(binary)], check=True, capture_output=True, text=True)

    def test_inline_virtual_body_is_rejected_before_compilation(self):
        for path, declaration, inline in (
            (CONTENT.with_suffix('.h'), f'virtual bool {METHOD}();',
             f'virtual bool {METHOD}() {{ return true; }}'),
            (CHROME.with_suffix('.h'), f'bool {METHOD}() override;',
             f'bool {METHOD}() override {{ return !argon::IsExitInProgress(); }}'),
        ):
            with self.subTest(header=path), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                self.source_tree(root)
                header = root / path
                header.write_text(header.read_text().replace(declaration, inline))
                with self.assertRaisesRegex(ValueError, 'declaration-only header'):
                    verify_renderer_gate(root)
