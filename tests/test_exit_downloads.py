"""Exercise the production C++ download guard with late initialization and Resume events."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
ADAPTER = r"""
#include <algorithm>
#include <cassert>
#include <functional>
#include <iostream>
#include <memory>
#include <set>
#include <utility>
#include <vector>
constexpr int VectorExperimental = 1;
template<class T, int Traits = 0> class raw_ptr {
 public:
  raw_ptr(T* value = nullptr) : value_(value) {}
  T* get() const { return value_; }
  T* operator->() const { return value_; }
  operator T*() const { return value_; }
  raw_ptr& operator=(T* value) { value_ = value; return *this; }
 private: T* value_;
};
namespace base {
template<class Signature> class OnceCallback;
template<> class OnceCallback<void(bool)> {
 public:
  template<class F> OnceCallback(F callback) : callback_(std::move(callback)) {}
  void Run(bool success) && { auto callback = std::move(callback_); callback(success); }
 private: std::function<void(bool)> callback_;
};
}
namespace download {
class DownloadItem {
 public:
  enum State { IN_PROGRESS, COMPLETE };
  class Observer {
   public:
    virtual ~Observer() = default;
    virtual void OnDownloadUpdated(DownloadItem*) {}
    virtual void OnDownloadDestroyed(DownloadItem*) {}
  };
  ~DownloadItem() {
    auto copy = observers;
    for (auto* observer : copy) observer->OnDownloadDestroyed(this);
    assert(observers.empty());
  }
  State GetState() const { return state; }
  bool IsPaused() const { return paused; }
  void AddObserver(Observer* observer) {
    assert(std::find(observers.begin(), observers.end(), observer) == observers.end());
    observers.push_back(observer);
  }
  void RemoveObserver(Observer* observer) { std::erase(observers, observer); }
  void Pause() { paused = true; ++pauses; Notify(); }
  void Resume() { paused = false; Notify(); }
  void Notify() {
    auto copy = observers;
    for (auto* observer : copy) observer->OnDownloadUpdated(this);
  }
  bool paused = false;
  int pauses = 0;
  State state = IN_PROGRESS;
  std::vector<Observer*> observers;
};
}
namespace content {
using download::DownloadItem;
class DownloadManager {
 public:
  using DownloadVector = std::vector<raw_ptr<download::DownloadItem>>;
  class Observer {
   public:
    virtual ~Observer() = default;
    virtual void OnDownloadCreated(DownloadManager*, download::DownloadItem*) {}
    virtual void OnManagerInitialized() {}
    virtual void ManagerGoingDown(DownloadManager*) {}
  };
  ~DownloadManager() { Shutdown(); }
  void AddObserver(Observer* observer) { observers.push_back(observer); }
  void RemoveObserver(Observer* observer) { std::erase(observers, observer); }
  bool IsManagerInitialized() { return initialized; }
  void GetAllDownloads(DownloadVector* result) { result->assign(items.begin(), items.end()); }
  void Create(download::DownloadItem* item) {
    if (std::find(items.begin(), items.end(), item) == items.end()) items.push_back(item);
    auto copy = observers;
    for (auto* observer : copy) observer->OnDownloadCreated(this, item);
  }
  void Initialize() {
    initialized = true;
    auto copy = observers;
    for (auto* observer : copy) observer->OnManagerInitialized();
  }
  void Shutdown() {
    if (closed) return;
    closed = true;
    auto copy = observers;
    for (auto* observer : copy) observer->ManagerGoingDown(this);
    assert(observers.empty());
  }
  bool initialized = false;
  bool closed = false;
  std::vector<Observer*> observers;
  std::vector<download::DownloadItem*> items;
};
}
bool g_exiting = true;
"""
SCENARIOS = r"""
int main() {
  {
    content::DownloadManager manager;
    download::DownloadItem history, fresh, completed;
    completed.state = download::DownloadItem::COMPLETE;
    int callbacks = 0;
    {
      DownloadGuard guard(&manager);
      guard.PauseWhenReady([&](bool ready) { assert(ready); ++callbacks; });
      assert(callbacks == 0);
      manager.Create(&history);
      assert(history.paused && history.pauses == 1);
      assert(callbacks == 0);
      manager.Initialize();
      assert(callbacks == 1);
      manager.Create(&history);
      assert(history.observers.size() == 1);
      manager.Create(&fresh);
      fresh.Resume();
      assert(fresh.paused && fresh.pauses == 2);
      manager.Create(&completed);
      assert(completed.pauses == 0);
      auto transient = std::make_unique<download::DownloadItem>();
      manager.Create(transient.get());
      transient.reset();
      g_exiting = false;
      fresh.Resume();
      assert(!fresh.paused);
    }
    assert(history.observers.empty() && fresh.observers.empty() && completed.observers.empty());
  }
  g_exiting = true;
  {
    content::DownloadManager manager;
    download::DownloadItem item;
    manager.Create(&item);
    manager.initialized = true;
    DownloadGuard guard(&manager);
    bool done = false;
    guard.PauseWhenReady([&](bool ready) { assert(ready && item.paused); done = true; });
    assert(done);
  }
  {
    content::DownloadManager manager;
    download::DownloadItem item;
    DownloadGuard guard(&manager);
    int failures = 0;
    guard.PauseWhenReady([&](bool ready) { assert(!ready); ++failures; });
    manager.Create(&item);
    manager.Shutdown();
    assert(failures == 1 && item.observers.empty());
    guard.PauseWhenReady([&](bool ready) { assert(!ready); ++failures; });
    assert(failures == 2);
  }
  std::cout << "PASS: production download guard, startup, Resume and teardown" << std::endl;
}
"""

def run_download_guard(download_vector_alias=None):
    """Compile the production guard; upstream validation supplies its real vector alias."""
    native = (ROOT / "chromium_overlay/chrome/browser/android/argon_exit.cc").read_text()
    guard = native.split("// BEGIN ARGON_DOWNLOAD_GUARD", 1)[1].split("// END ARGON_DOWNLOAD_GUARD", 1)[0]
    adapter = ADAPTER
    if download_vector_alias is not None:
        adapter = adapter.replace(
            'using DownloadVector = std::vector<raw_ptr<download::DownloadItem>>;',
            download_vector_alias)
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "guard.cc"
        binary = Path(directory) / "guard"
        source.write_text(adapter + guard + SCENARIOS)
        compiled = subprocess.run(["g++", "-std=c++20", "-Wall", "-Wextra", "-Werror",
            str(source), "-o", str(binary)], capture_output=True, text=True)
        if compiled.returncode:
            raise AssertionError(compiled.stdout + compiled.stderr)
        result = subprocess.run([str(binary)], capture_output=True, text=True)
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)
        return result.stdout


class ExitDownloadTests(unittest.TestCase):
    def test_explicit_termination_cancels_only_download_auto_resume_jobs(self):
        source = (ROOT / "chromium_overlay/titanium/chromium_src/chrome/android/java/src"
                  / "org/chromium/chrome/browser/exit/ArgonExitCoordinator.java").read_text()
        self.assertEqual(source.count("ApplicationLifetime.terminate(false);"), 1)
        self.assertEqual(source.count("terminateAfterExit();"), 2)
        finish = source.split("public void finished(boolean recovery)", 1)[1].split(
            "public void failed(", 1)[0]
        self.assertIn("} else {\n                    terminateAfterExit();", finish)
        self.assertIn("stopDownloadService();\n                terminateAfterExit();", source)
    @unittest.skipUnless(shutil.which("java"), "requires JDK")
    def test_scheduler_failure_does_not_skip_other_jobs_or_termination(self):
        source = next((ROOT / "chromium_overlay").rglob("ArgonExitCoordinator.java")).read_text()
        start = source.index("private static void terminateAfterExit()")
        helper = source[start:source.index("\n    }", start) + 6]
        harness = """
class ExitJobs {
    static int failure, lookups, exits;
    static String attempts;
    static class ContextUtils { static Object getApplicationContext() { return new Object(); } }
    static class TaskIds {
        static final int DOWNLOAD_AUTO_RESUMPTION_JOB_ID = 1;
        static final int DOWNLOAD_AUTO_RESUMPTION_UNMETERED_JOB_ID = 2;
        static final int DOWNLOAD_AUTO_RESUMPTION_ANY_NETWORK_JOB_ID = 3;
    }
    static class Log { static void w(String tag, String format, int id) {} }
    static class BackgroundTaskSchedulerFactory {
        static BackgroundTaskSchedulerFactory getScheduler() {
            if (++lookups == 1 && failure == -1) throw new IllegalStateException();
            return new BackgroundTaskSchedulerFactory();
        }
        void cancel(Object context, int id) {
            assert exits == 0;
            attempts += id;
            if (id == failure) throw new IllegalStateException();
        }
    }
    static class ApplicationLifetime {
        static void terminate(boolean restart) { assert !restart; exits++; }
    }
    """ + helper + """
    public static void main(String[] args) {
        for (failure = -1; failure <= 3; failure++) {
            attempts = "";
            lookups = exits = 0;
            terminateAfterExit();
            assert exits == 1 && attempts.equals(failure == -1 ? "23" : "123");
        }
    }
}
"""
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "ExitJobs.java"
            path.write_text(harness)
            subprocess.run(["java", "-ea", str(path)], check=True)

    @unittest.skipUnless(shutil.which("g++"), "C++ compiler required")
    def test_late_history_resume_and_manager_destruction(self):
        self.assertIn("PASS: production download guard", run_download_guard())
