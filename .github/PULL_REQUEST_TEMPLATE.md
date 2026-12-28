## Summary

What workflow changes? Link the issue and describe the previous behavior.

## Testing evidence

Include commands, versions and results. Mark any untested platform explicitly.

| Platform | Reproduction and result |
| --- | --- |
| macOS | |
| Linux | |

## Review checklist

- [ ] I ran `python3 -I scripts/git_ai_guard.py check HEAD` in a full clone. No AI identities, co-author trailers or session IDs appear in the change.
- [ ] I checked the diff, logs and screenshots for private paths, repository URLs, prompts and tokens.
- [ ] The change adds no client telemetry and leaves CLI credentials and global configuration untouched.
- [ ] I preserved MITNC-1.1, NOTICE, CMI headers and upstream licenses.
