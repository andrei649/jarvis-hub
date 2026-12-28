;;; agent_shell.el --- agent-shell with Nerva as its agent -*- lexical-binding: t; -*-

;; Emacs's settings for tests/test_h542_two_hosts.py: the ones docs/ACP_EDITORS.md gives a person,
;; read from that page, with the paths of this computer in place of the example's.  The rest is
;; Emacs's own.

;;; Code:

(let ((editors (getenv "ACP_EDITORS")))
  (dolist (name '("shell-maker" "acp.el" "agent-shell"))
    (add-to-list 'load-path (expand-file-name name editors))))

(with-temp-buffer
  (insert-file-contents (getenv "NERVA_PAGE"))
  (re-search-forward "^```elisp$")
  (delete-region (point-min) (point))
  (re-search-forward "^```$")
  (delete-region (match-beginning 0) (point-max))
  (pcase-dolist (`(,example . ,here)
                 '(("/home/you/jarvis-hub/.venv/bin/python" . "NERVA_PYTHON")
                   ("/home/you/jarvis-hub/scripts/nerva.py" . "NERVA_SCRIPT")
                   ("/home/you/.config/nerva/admin-token" . "NERVA_TOKEN_FILE")))
    (goto-char (point-min))
    (search-forward example)
    (replace-match (getenv here) t t))
  (eval-buffer))

(setq agent-shell-show-welcome-message nil
      ;; An earlier conversation is opened with `session/resume'; Neovim uses `session/load'.
      agent-shell-session-restore-verbosity 'minimal
      make-backup-files nil)

;; What a test does and reads.  A key is a key press in the chat's own buffer.
(defvar nerva-chat nil "The chat the test looks at.")

(defun nerva-open (folder strategy)
  "Open a chat in FOLDER: a `new' one or, by STRATEGY, the `latest' of that folder."
  (let ((default-directory (file-name-as-directory folder))
        (agent-shell-session-strategy strategy))
    (setq nerva-chat (agent-shell-start :config (nerva-agent)))
    (buffer-name nerva-chat)))

(defun nerva-session ()
  "The conversation's id, or nil while the agent starts."
  (with-current-buffer nerva-chat
    (map-nested-elt agent-shell--state '(:session :id))))

(defun nerva-screen ()
  "What stands in the chat."
  (with-current-buffer nerva-chat
    (buffer-substring-no-properties (point-min) (point-max))))

(defun nerva-press (keys)
  "Press KEYS in the chat."
  (switch-to-buffer nerva-chat)
  (execute-kbd-macro (kbd keys)))

(defun nerva-close ()
  "Kill the chat's buffer."
  (kill-buffer nerva-chat)
  t)

(defun nerva-type (text)
  "Type TEXT at the chat's prompt and send it."
  (switch-to-buffer nerva-chat)
  (goto-char (point-max))
  (insert text)
  (call-interactively (key-binding (kbd "RET"))))

(defun nerva-steer (text)
  "Type TEXT while an answer runs, and send it into that answer."
  (switch-to-buffer nerva-chat)
  (goto-char (point-max))
  (insert text)
  (call-interactively (key-binding (kbd "M-RET"))))

(provide 'agent_shell)
;;; agent_shell.el ends here
