"""Production Hermes entry point for the robot integration."""

from .robot_tool import register_robot


def register(ctx):
    register_robot(ctx, production=True)
