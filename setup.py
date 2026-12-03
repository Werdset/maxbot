from setuptools import setup, find_packages

setup(
    name="umaxbot",
    version="0.4.0",
    description="Async framework for building bots for MAX messenger (aiogram-style)",
    long_description=open("README.md", encoding="utf-8").read(),
    long_description_content_type="text/markdown",
    author="werdset",
    author_email="vladimirwerdset@gmail.com",
    url="https://github.com/werdset/maxbot",
    packages=find_packages(),
    install_requires=[
        "httpx>=0.24.0",
        "pydantic>=2.0,<3"
    ],
    extras_require={"redis": ["redis>=5.0"], "test": ["fakeredis>=2.23"]},
    python_requires=">=3.10",
    classifiers=[
        "Programming Language :: Python :: 3",
        "Framework :: AsyncIO",
        "License :: OSI Approved :: MIT License",
        "Operating System :: OS Independent",
    ],
)

