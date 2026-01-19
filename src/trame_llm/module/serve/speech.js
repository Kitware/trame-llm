class TrameSpeechRecognizer {
  constructor(speechRecognizer) {
    this.pendingRecognition = false;
    this.speechRecognizer = speechRecognizer;
    this.speechRecognizer.continuous = false;
    this.speechRecognizer.interimResults = false;
    this.speechRecognizer.lang = "en-US";
    this.lastTranscript = "";
    this.triggers = {
      done: null,
      error: null,
      end: null,
    };

    // callbacks
    speechRecognizer.onresult = (event) => {
      this.pendingRecognition = false;
      const transcript = event.results[0][0].transcript;
      if (this.triggers.done) {
        trame.trigger(this.triggers.done, [transcript]);
        return;
      }
      console.error("trame speech done but missing trigger");
      console.log("trame speech transcript:", transcript);
    };
    speechRecognizer.onerror = (event) => {
      this.pendingRecognition = false;
      if (this.triggers.error) {
        trame.trigger(this.triggers.error, [event.error]);
        return;
      }
      console.error("trame speech error", event);
    };
    speechRecognizer.onend = (event) => {
      this.pendingRecognition = false;
      if (this.triggers.end) {
        trame.trigger(this.triggers.end, []);
        return;
      }
      console.info("trame speech end", event);
    };
  }

  setLang(value) {
    this.speechRecognizer.lang = value;
  }

  configure(doneTrigger, errorTrigger, endTrigger) {
    this.triggers.done = doneTrigger;
    this.triggers.error = errorTrigger;
    this.triggers.end = endTrigger;
  }

  start(doneTrigger, errorTrigger, endTrigger) {
    if (this.pendingRecognition) {
      return;
    }
    this.pendingRecognition = true;
    this.triggers.done = doneTrigger;
    this.triggers.error = errorTrigger;
    this.triggers.end = endTrigger;
    this.speechRecognizer.start();
  }
  stop() {
    this.pendingRecognition = false;
    this.speechRecognizer.stop();
  }
}
(() => {
  // Access the real browser window
  const realWindow = window.parent || window.top || globalThis || self;

  // Use Web Speech API for real-time transcription
  const SpeechRecognition =
    realWindow.SpeechRecognition || realWindow.webkitSpeechRecognition;

  if (SpeechRecognition) {
    trame.refs.speech_recognition = new TrameSpeechRecognizer(
      new SpeechRecognition(),
    );
    trame.state.set("trame_speech_allowed", true);
  }
})();
