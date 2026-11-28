"""Backward-compatible entry point for publishing processed outputs."""

from scripts.publish_outputs import main, publish_outputs

backup_to_cloud = publish_outputs


if __name__ == "__main__":
    main()